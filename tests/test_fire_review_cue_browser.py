"""Opt-in isolated SAINetset still. Only camera capture is substituted."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


PHOTO_SHA = '086f8abbf10ec6cad6d0890bb59389ba2f94e94490ed71538b9ab2365b2372b0'


def _browser(expected_sha=PHOTO_SHA):
    from playwright.sync_api import expect, sync_playwright
    desk, user, password, frame_id, box = json.load(sys.stdin)
    folder = os.getenv('GA_FIRE_CUE_SCREENSHOTS')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1280, height=800), locale='zh-CN')
        page.set_default_timeout(9500)
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)[:90]))
        review = page.locator('.iv-camera .ivr-review')
        frame = review.locator('.ivr-frame')
        dialog = frame.locator('.ia-photo dialog[open]')
        image = dialog.locator('.ivr-canvas img')
        cue = dialog.locator('.ivr-cue')

        def button(name, scope=dialog):
            return scope.get_by_role('button', name=name, exact=True)

        def open_review(saved=False):
            button('智能体管理', page).click()
            button('视频值守', page).click()
            review.get_by_role('button', name=re.compile('^画面复核与抽查')).click()
            hints = review.get_by_role('button', name=re.compile('^补查线索'))
            if saved:
                hints.click()
                button('有烟 1', review).click()
            expect(hints).to_have_attribute('aria-pressed', 'true')
            expect(frame).to_have_count(1)
            frame.locator('.ia-thumb').click()
            expect(button('标记烟羽')).to_be_visible()
            digest = image.evaluate("""async img => {
              const data = await (await fetch(img.src)).arrayBuffer();
              const hash = await crypto.subtle.digest('SHA-256',data);
              return Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
            }""")
            assert digest == expected_sha
            expect(dialog.locator('.ivr-region,.ivr-cue')).to_have_count(0)

        page.goto(desk)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        open_review()
        for width in (1280, 320, 390):
            page.set_viewport_size(dict(width=width, height=800))
            def check_toolbar():
                assert dialog.evaluate("""d=>{
                    const bounds = [...d.querySelectorAll(':scope > button, .ivr-region-head button')]
                      .map(b=>b.getBoundingClientRect());
                    return bounds.length===6 && bounds.every((b,i)=>b.left>=0 && b.right<=innerWidth
                      && b.height<=44 && (!i || b.left>=bounds[i-1].right-(i===2||i===3?1:0)));
                }""")
            check_toolbar()
            original = image.bounding_box()
            button('放大疑点').click()
            check_toolbar()
            expect(cue).to_be_in_viewport(ratio=.98)
            expect(button('还原画面')).to_have_attribute('aria-pressed', 'true')
            assert image.bounding_box()['width'] > 1.9 * original['width']
            # The overlay must point to the saved detector box in image coordinates.
            assert cue.evaluate("""(el,box)=>{
              const img=el.parentElement.querySelector('img').getBoundingClientRect();
              const r=el.getBoundingClientRect();
              return [r.left-img.left,r.top-img.top,r.right-img.left,r.bottom-img.top]
                .every((v,i)=>Math.abs(v-box[i]*(i%2?img.height:img.width))<1);
            }""", box)
            expect(dialog.locator('.ivr-region')).to_have_count(0)
            if folder:
                Path(folder).mkdir(parents=True, exist_ok=True)
                dialog.screenshot(path=str(Path(folder)/f'review-cue-{width}.png'))
            button('还原画面').click()
            expect(cue).to_have_count(0)
            restored = image.bounding_box()
            assert all(abs(restored[k]-v) < 1 for k,v in original.items())

        button('放大疑点').click()
        button('标记烟羽').click()
        expect(cue).to_have_count(0)
        expect(button('保存为有烟')).to_be_disabled()
        button('取消').click()
        button('放大疑点').click()
        expect(cue).to_be_visible()
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/review')) as saved:
            button('有烟').click()
        assert saved.value.ok
        payload = saved.value.request.post_data_json
        assert payload['action'] == 'hint_label' and payload['frame_id'] == frame_id
        assert payload['label'] == 'smoke' and 'region' not in payload
        expect(frame).to_have_count(0)
        expect(review).to_contain_text('已记录未报警的烟雾画面')
        page.reload()
        open_review(saved=True)
        expect(button('有烟')).to_have_attribute('aria-pressed', 'true')
        expect(button('放大疑点')).to_have_count(0)
        expect(frame.locator('.ivr-marked')).to_have_count(0)
        button('关闭大图').click()
        assert not errors
        browser.close()


def _reopen():
    """Authenticate in a fresh API process, without fixture patches or a session cache."""
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', db.database)
    from generic_agents.api import app
    (user,password,wid), path, identity, box, expected_sha = json.load(sys.stdin)
    with TestClient(app) as client:
        assert client.post('/api/login',json={'username':user,'password':password}).status_code == 200
        client.headers.update({'X-Workspace-ID':wid})
        data = client.get(path,params={'view':'hints' if box else 'confirmed'})
        assert data.status_code == 200
        frame, = data.json()['frames']
        assert frame['id'] == identity and 'region' not in frame
        assert frame.get('review_cue') == box and frame['label'] == (None if box else 'smoke')
        photo = client.get(path+'/hint/'+identity)
        assert photo.status_code == 200 and sha256(photo.content).hexdigest() == expected_sha


if __name__ == '__main__':
    if sys.argv[1:] == ['--reopen']:
        _reopen()
    elif sys.argv[1:] == ['--parallel']:
        _browser('90b9d7e6018717e60f76a85e2c85907f6be47b4ae52d0a07b8d7db429554cad1')
    else:
        _browser()
else:
    import pytest
    import uvicorn
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.fire_review import FireFrame
    from generic_agents.industry_automation import IndustryAlarm
    from generic_agents.models import now
    from tests.test_fire_review import _endpoint
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_FIRE_CUE_PHOTO'), reason='Needs verified SAINetset original')
    def test_review_cue_never_supplies_a_human_region(client, account, monkeypatch):
        raw = Path(os.environ['GA_FIRE_CUE_PHOTO']).read_bytes()
        assert sha256(raw).hexdigest() == PHOTO_SHA

        def capture(gateway, channel, validate, seconds):
            validate()
            return [(now(), raw)]

        monkeypatch.setattr(worker, 'capture', capture)
        for wid, url, current, _, _ in _station(client, account):
            assert worker.watch_once(wid)
            process(wid)
            engine().dispose()
            row = current()
            assert not row['issue'] and row['pending_hints'] == 1
            assert not row['latest']['alarm'] and row['latest']['category'] == 'weak'
            assert _ok(client.get(url+'/alerts'))['total'] == 0
            path = _endpoint(url, current)
            pending, = _ok(client.get(path+'?view=hints'))['frames']
            assert pending['label'] is None and 'region' not in pending
            assert len(pending['review_cue']) == 4
            assert current.staff.get(path+'/hint/'+pending['id']).status_code == 403
            def reopen(box):
                subprocess.run([sys.executable,'-m','tests.test_fire_review_cue_browser','--reopen'],
                    env={**os.environ,'GA_STORAGE_DIR':str(settings().storage_dir)},
                    input=json.dumps([account,path,pending['id'],box,PHOTO_SHA]), text=True, check=True, timeout=35)
            reopen(pending['review_cue'])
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
                args = [desk, account[0], account[1], pending['id'], pending['review_cue']]
                subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON', sys.executable), __file__],
                               input=json.dumps(args), text=True, check=True, timeout=65)
            finally:
                server.should_exit = True
                thread.join(5)
            engine().dispose()
            done, = _ok(client.get(path+'?view=confirmed'))['frames']
            assert done['id'] == pending['id'] and done['label'] == 'smoke'
            reopen(None)
            assert 'review_cue' not in done and 'region' not in done
            assert current()['pending_hints'] == 0
            with Session(engine()) as db:
                saved = db.scalars(select(FireFrame).filter_by(workspace_id=wid, id=done['id'])).one()
                assert saved.data['sha'] == PHOTO_SHA and saved.label == 'smoke'
                assert 'region' not in saved.data and saved.task_id is None
                assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
            assert _ok(client.get(url+'/alerts'))['total'] == 0
            assert not _ok(client.get(url+'/tasks'))['items']
