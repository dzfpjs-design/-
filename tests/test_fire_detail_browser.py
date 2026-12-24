"""Exercise the operator's same-exposure review on an isolated station."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


def _reopen():
    """Read both pictures and the decision without the worker or its test patches."""
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', db.database)
    from generic_agents.api import app
    (user, password, wid), path, identity, box, hashes, reviewed, lossless = json.load(sys.stdin)
    with TestClient(app) as client:
        assert client.post('/api/login', json={'username': user, 'password': password}).status_code == 200
        client.headers.update({'X-Workspace-ID': wid})
        view = 'detail_done' if reviewed else 'detail'
        result = client.get(path, params={'view': view})
        assert result.status_code == 200
        data = result.json()
        assert data['detail'] == int(not reviewed) and data['detail_done'] == int(reviewed)
        frame, = data['frames']
        assert frame['detail'] and frame['detail_id'] == frame['id'] == identity
        assert 'region' not in frame and frame.get('review_cue') == (None if reviewed else box)
        assert frame['label'] == ('uncertain' if reviewed else None)
        assert bool(frame.get('detail_lossless')) == lossless
        for suffix, expected in zip(('', '/high'), hashes, strict=True):
            response = client.get(f'{path}/detail/{identity}{suffix}')
            assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
            assert response.headers['content-type'] == ('image/png' if lossless and suffix else 'image/jpeg')
            assert sha256(response.content).hexdigest() == expected


def _browser():
    from playwright.sync_api import expect, sync_playwright
    desk, user, password, identity, box, hashes, wire, lossless = json.load(sys.stdin)
    folder = os.getenv('GA_DETAIL_OUTPUT')
    if lossless and folder:
        folder = str(Path(folder) / "lossless")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1280, height=800), locale='zh-CN')
        page.set_default_timeout(9500)
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)[:90]))
        station = '#iv-row-'+wire['grant'] if wire else '.iv-camera'
        review = page.locator(station+' .ivr-review')
        frame = review.locator('.ivr-frame')
        dialog = frame.locator('.ia-photo dialog[open]')
        image = dialog.locator('.ivr-canvas img')
        cue = dialog.locator('.ivr-cue')

        def button(name, scope=dialog):
            if lossless:
                name = {'高清': '无损截图', '原图': '常规截图'}.get(name, name)
            return scope.get_by_role('button', name=name, exact=True)

        def verify_photo(high):
            expect(button('高清' if high else '原图')).to_have_attribute('aria-pressed', 'true')
            actual = image.evaluate("""async img => {
              await img.decode();
              const data = await (await fetch(img.src)).arrayBuffer();
              const hash = await crypto.subtle.digest('SHA-256',data);
              return Array.from(new Uint8Array(hash), b=>b.toString(16).padStart(2,'0')).join('');
            }""")
            assert actual == hashes[int(high)]
            expect(dialog.locator('.ivr-region')).to_have_count(0)

        def open_review(saved=False):
            button('智能体管理', page).click()
            button('视频值守', page).click()
            review.get_by_role('button', name=re.compile('^画面复核与抽查')).click()
            tab = '^补查线索' if wire and wire['linked'] else '^高清复核'
            detail = review.get_by_role('button', name=re.compile(tab))
            if saved:
                detail.click()
                button('已核对 1', review).click()
            expect(detail).to_have_attribute('aria-pressed', 'true')
            expect(frame).to_have_count(1)
            frame.locator('.ia-thumb').click()
            expect(button('标记烟羽')).to_be_visible()
            expect(cue).to_have_count(0)
            verify_photo(False)

        def verify_focus(width):
            expect(cue).to_be_in_viewport(ratio=.98)
            assert cue.evaluate("""(el,box)=>{
              const img=el.parentElement.querySelector('img').getBoundingClientRect();
              const r=el.getBoundingClientRect();
              return [r.left-img.left,r.top-img.top,r.right-img.left,r.bottom-img.top]
                .every((v,i)=>Math.abs(v-box[i]*(i%2?img.height:img.width))<1);
            }""", box)
            assert dialog.evaluate("""d => [...d.querySelectorAll('button')].every(button=>{
                const b = button.getBoundingClientRect();
                if (!b.width || !b.height) return true;
                return b.left>=0 && b.right<=innerWidth && b.top>=0 && b.bottom<=innerHeight
                  && button.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2));
            })"""), width
            assert dialog.evaluate("""d => {
              const controls = [...d.querySelectorAll('button,[role=alert]')]
                .map(el=>el.getBoundingClientRect()).filter(r=>r.width && r.height);
              return d.scrollWidth<=d.clientWidth+1 && d.scrollHeight<=d.clientHeight+1 &&
                controls.every((a,i)=>controls.slice(i+1).every(b=>
                  Math.min(a.right,b.right)-Math.max(a.left,b.left)<=1 ||
                  Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)<=1));
            }"""), width

        page.goto(desk)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        open_review()
        if wire:
            button('放大疑点').click()
            button('高清').click()
            verify_photo(True)
            verify_focus(1280)
            dialog.screenshot(path=str(Path(wire['folder'])/'paired.png'))
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/review')) as saved:
                button('看不清').click()
            assert saved.value.ok
            action = 'hint_label' if wire['linked'] else 'detail_label'
            payload = saved.value.request.post_data_json
            assert payload['action'] == action and payload['frame_id'] == identity and 'region' not in payload
            expect(button('已核对 1', review)).to_be_visible()
            page.reload()
            open_review(saved=True)
            expect(button('看不清')).to_have_attribute('aria-pressed', 'true')
            button('高清').click()
            verify_photo(True)
            button('关闭大图').click()
            review.screenshot(path=str(Path(wire['folder'])/'reviewed.png'))
            assert not errors
            browser.close()
            return
        # A failed second image must not replace the standard shot or lose the current focus.
        high_url = '**/review/detail/'+identity+'/high'
        for width in (1280, 700, 640, 320, 390):
            page.set_viewport_size(dict(width=width, height=800))
            button('放大疑点').click()
            verify_focus(width)
            position = image.bounding_box()
            if width in (1280, 700, 320):
                page.route(high_url, lambda route: route.fulfill(status=503), times=1)
                button('高清').click()
                expect(dialog.locator('.ivr-quality [role=alert]')).to_be_visible()
                verify_focus(width)
                verify_photo(False)
                button('重试无损截图' if lossless else '重试高清').click()
            else:
                button('高清').click()
            verify_photo(True)
            verify_focus(width)
            assert all(abs(image.bounding_box()[k]-v) < 1 for k, v in position.items())
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                dialog.screenshot(path=str(Path(folder)/f'detail-{width}.png'))
            button('原图').click()
            verify_photo(False)
            verify_focus(width)
            button('还原画面').click()
            expect(cue).to_have_count(0)

        button('高清').click()
        verify_photo(True)
        button('放大疑点').click()
        button('标记烟羽').click()
        expect(cue).to_have_count(0)
        expect(button('保存为有烟')).to_be_disabled()
        button('取消').click()
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/review')) as saved:
            button('看不清').click()
        assert saved.value.ok
        payload = saved.value.request.post_data_json
        assert payload['action'] == 'detail_label' and payload['frame_id'] == identity
        assert payload['label'] == 'uncertain' and 'region' not in payload
        expect(frame).to_have_count(0)
        expect(button('已核对 1', review)).to_be_visible()
        page.reload()
        open_review(saved=True)
        expect(button('看不清')).to_have_attribute('aria-pressed', 'true')
        expect(button('放大疑点')).to_have_count(0)
        button('高清').click()
        verify_photo(True)
        # Amend and restore the judgment on the reviewed item, without creating a second pending task.
        for title, label, version in [('未见烟', 'clear', 2), ('看不清', 'uncertain', 3)]:
            with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/review')) as changed:
                button(title).click()
            assert changed.value.ok
            body = changed.value.request.post_data_json
            assert body['detail_version'] == version and body['label'] == label
            expect(button(title, frame)).to_have_attribute('aria-pressed', 'true')
            if version == 2:
                frame.locator('.ia-thumb').click()
                verify_photo(False)
        # An authorization refusal invalidates the previous view, unlike the 503 above.
        frame.locator('.ia-thumb').click()
        verify_photo(False)
        page.route(high_url, lambda route: route.fulfill(status=403), times=1)
        button('高清').click()
        expect(button('重新读取', review)).to_be_visible()
        expect(frame).to_have_count(0)
        button('重新读取', review).click()
        expect(frame).to_have_count(1)
        expect(button('看不清', frame)).to_have_attribute('aria-pressed', 'true')
        assert not errors
        browser.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--reopen']:
        _reopen()
    else:
        _browser()
else:
    import pytest
    import uvicorn

    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.db import engine
    from tests.test_industry_video import _station
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_DETAIL_PAIR'), reason='Requires the opened same-exposure photo pair')
    @pytest.mark.parametrize('lossless', [False, pytest.param(True, marks=pytest.mark.skipif(
        not os.getenv('GA_DETAIL_RGB_FRAME'), reason='Requires the verified pre-JPEG image'))])
    def test_same_exposure_operator_review_reopens_without_a_training_label(client, account, monkeypatch, lossless):
        from tests.test_fire_detail_review import seed_detail
        for station in _station(client, account):
            wid, current, endpoint, standard, high = seed_detail(
                client, station, monkeypatch, real=True, lossless=lossless)
            hashes = [sha256(shot).hexdigest() for shot in (standard, high)]
            assert hashes[0] != hashes[1]
            url = station[1]
            frame, = _ok(client.get(endpoint+'?view=detail'))['frames']
            identity, box = frame['id'], frame['review_cue']
            assert box and not frame['label'] and 'region' not in frame
            for suffix in ('', '/high'):
                assert current.staff.get(f'{endpoint}/detail/{identity}{suffix}').status_code == 403

            def reopen(reviewed):
                engine().dispose()
                subprocess.run([sys.executable, '-m', 'tests.test_fire_detail_browser', '--reopen'],
                               env={**os.environ, 'GA_STORAGE_DIR': str(settings().storage_dir)},
                               input=json.dumps([account, endpoint, identity, box, hashes, reviewed, lossless]),
                               text=True, check=True, timeout=45)

            reopen(False)
            visit(monkeypatch, url, wid, account, identity, box, hashes, lossless=lossless)
            reopen(True)
            assert not _ok(client.get(url+'/tasks'))['items']
            assert not _ok(client.get(url+'/alerts'))['total']


    def visit(monkeypatch, url, wid, account, identity, box, hashes, wire=None, *, lossless=False):
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                               lifespan='off', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            desk = f"{site}/setup/?view=industry&instance={url.split('/')[-1]}&workspace={wid}"
            args = [desk, account[0], account[1], identity, box, hashes, wire, lossless]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                           input=json.dumps(args), text=True, check=True, timeout=85)
        finally:
            server.should_exit = True
            thread.join(5)
