"""Opt-in isolated replay with the deployment decoder, model worker, database and browser."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit


def _check_overlay(img, markers, expected):
    # The thumbnail uses object-fit: contain. Its letterbox is not part of
    # the camera image. Compare the four sides on both large and small views.
    rect = img.evaluate("""img => {
        const r = img.getBoundingClientRect()
        const scale = Math.min(r.width/img.naturalWidth, r.height/img.naturalHeight)
        const w = img.naturalWidth*scale, h = img.naturalHeight*scale
        return {x:r.x+(r.width-w)/2, y:r.y+(r.height-h)/2, width:w, height:h}
    }""")
    assert rect['width'] > 0 and rect['height'] > 0
    for index, region in enumerate(expected):
        marker = markers.nth(index)
        assert marker.get_attribute('data-kind') == region['kind']
        # Use the SVG geometry, not Playwright's stroke-inclusive bounds.
        pos = marker.evaluate("""node => {
            const {x,y,width,height} = node.getBoundingClientRect()
            return {x,y,width,height}
        }""")
        left, top, right, bottom = region['box']
        assert abs(pos['x'] - rect['x'] - left*rect['width']) < 1.5
        assert abs(pos['y'] - rect['y'] - top*rect['height']) < 1.5
        assert abs(pos['width'] - (right-left)*rect['width']) < 1.5, (rect,pos,region)
        assert abs(pos['height'] - (bottom-top)*rect['height']) < 1.5


def preview():
    from playwright.sync_api import sync_playwright, expect
    url, user, password, directory, metadata, _ = json.load(sys.stdin)
    folder = Path(directory)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=1280, height=840), locale='zh-CN')
        errors = []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert initial.value.json()['total'] == 0
        (folder/'ready').touch()
        card = page.locator('section.ia-inbox button.ia-alert-item').filter(has_text='疑似烟雾')
        bell = page.locator('.ia-alert-toggle')
        expect(bell).to_contain_text('待签收 1', timeout=60000)
        positions = folder/'positions.json'
        deadline = time.monotonic() + 8
        while not positions.is_file():
            assert time.monotonic() < deadline, 'Missing task evidence'
            time.sleep(.05)
        expected = json.loads(positions.read_bytes())
        names = ('报警位置 1', '报警位置 2') if metadata['dual'] else ('报警位置', '另一处疑点')
        zoom = page.get_by_role('button', name='放大查看摄像头画面', exact=True)
        signed = page.locator('.ia-ack-done').first
        sign = page.get_by_role('button', name='签收任务', exact=True)
        for width, height in [(1280, 840), (390, 680)]:
            count = page.locator('.ia-smoke-count')
            if width == 390:
                # The task URL survives reload. The bell can load first and
                # briefly expand, then close when the task is restored.
                task_url = page.url
                assert 'task=' in task_url
                page.set_viewport_size(dict(width=width, height=height))
                page.reload()
                expect(bell).to_contain_text('待签收 1', timeout=12000)
                expect(page).to_have_url(task_url)
            else:
                expect(card).to_have_count(1, timeout=12000)
                card.click(timeout=6000)
            expect(count).to_be_visible(timeout=12000)
            expect(zoom.locator('rect')).to_have_count(2)
            _check_overlay(zoom.locator('img'), zoom.locator('rect'), expected)
            zoom.click()
            dialog = page.get_by_role('dialog', name='摄像头画面大图')
            img = dialog.locator('.ia-smoke-map img')
            expect(img).to_be_visible()
            assert dialog.evaluate('d=>d.scrollWidth<=d.clientWidth+1 && d.scrollHeight<=d.clientHeight+1')
            digest = img.evaluate("""async img => {
                const data = await (await fetch(img.src)).arrayBuffer();
                return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
                                  b => b.toString(16).padStart(2, '0')).join('');
            }""")
            assert digest == metadata['sha']
            expect(dialog.locator('.ia-smoke-box')).to_have_count(2)
            markers = dialog.locator('.ia-smoke-box')
            _check_overlay(img, markers, expected)
            image = img.bounding_box()
            dialog.screenshot(path=folder/f'areas-{width}.png')
            buttons = [dialog.get_by_role('button', name=name, exact=True) for name in names]
            for index, button in enumerate(buttons):
                button.click()
                expect(button).to_have_attribute('aria-pressed', 'true')
                expect(buttons[1-index]).to_have_attribute('aria-pressed', 'false')
                marker = markers.nth(index)
                expect(marker).to_be_in_viewport()
                full = marker.bounding_box()
                xy = expected[index]['box']
                assert full['width'] > image['width']*(xy[2]-xy[0])*1.8
                assert full['height'] > image['height']*(xy[3]-xy[1])*1.8
                _check_overlay(img, markers, expected)
            dialog.screenshot(path=folder/f'second-{width}.png')
            dialog.get_by_role('button', name='隐藏标记').click()
            expect(dialog.locator('.ia-smoke-box')).to_have_count(0)
            expect(buttons[1]).to_have_attribute('aria-pressed', 'true')
            dialog.get_by_role('button', name='显示标记').click()
            expect(dialog.locator('.ia-smoke-box')).to_have_count(2)
            dialog.get_by_role('button', name='恢复全图').click()
            expect(buttons[1]).to_have_attribute('aria-pressed', 'false')
            assert abs(img.bounding_box()['width']-image['width']) < 1
            dialog.get_by_role('button', name='关闭大图').click()
        if metadata['dual']:
            task, = parse_qs(urlsplit(task_url).query)['task']
            sign.click()
            expect(signed).to_be_visible()
            # A poll started by the signing page may finish as reload begins.
            # Verify the new document's own request and its response body.
            navigated = []
            page.once('framenavigated', lambda frame: navigated.append(frame))
            with page.expect_request(lambda req: bool(navigated) and req.frame == page.main_frame
                                     and req.url.endswith('/alerts') and req.method == 'GET') as after:
                page.reload()
            assert navigated == [page.main_frame]
            inbox = after.value.response()
            assert inbox is not None and inbox.ok and inbox.json()['total'] == 0
            expect(page).to_have_url(task_url)
            expect(signed).to_be_visible()
            expect(sign).to_have_count(0)
            expect(zoom.locator('rect')).to_have_count(2)
            _check_overlay(zoom.locator('img'), zoom.locator('rect'), expected)
            (folder/'signed').write_text(task)
        assert not errors
        browser.close()


if __name__ == '__main__':
    preview()
else:
    import pytest
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryTask
    from generic_agents.models import now
    from generic_agents.smoke_sequence import _aligned
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_continuity import alarms
    from tests.test_fire_alarm_areas import item
    from tests.test_industry_video import _station, process, worker
    from tests.test_setup_trial import _ok

    def _picture(dual):
        root = Path(os.environ['GA_FIRE_RESEARCH'])
        if dual:
            # Already decoded and encoded by the gateway. Re-encoding would
            # change the smoke detector's input and invalidate the comparison.
            key = '8e7affb0703677805b75e4096c3ad0540811f201a6424a49464b44c9cea5ba7d'
            picture = (root/'远近烟羽同屏-1219/archive'/key/'0.jpg').read_bytes()
            assert sha256(picture).hexdigest() == '382749c7ba7e0b7f2e387dd65c1efa2d377d5b84619d3d26cd6b5ef5301346e0'
            return picture
        raw = (root/'弱烟原幅-1218/sequence-68/00004.jpg').read_bytes()
        assert sha256(raw).hexdigest() == '9184e7b90b7c14a8bc96d50c4611c544770871db6685cded0ccae9165ee41734'
        return subprocess.check_output([os.environ['GA_VIDEO_DECODER_PYTHON'], '-c', """
from generic_agents.instance_live_video_runner import picture
from PIL import Image
import av, io, sys
image = Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB')
sys.stdout.buffer.write(picture(av.VideoFrame.from_image(image)))
"""], input=raw, timeout=20)

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Requires private paired camera data')
    @pytest.mark.parametrize('dual', [False, True], ids=['auxiliary', 'two-primary'])
    def test_paired_real_detections_after_login_and_reload(client, account, monkeypatch, tmp_path, dual):
        picture = _picture(dual)
        monkeypatch.setattr(worker, 'capture', lambda *args: [(now(), picture)])
        for station in _station(client, account):
            wid, url, current, change, _ = station
            metadata = dict(sha=sha256(picture).hexdigest(), dual=dual)
            with _duty_browser(client, account, station, monkeypatch, tmp_path,
                               viewer=__file__, late=metadata) as (actor, _):
                assert worker.watch_once(wid) and not current()['issue']
                process(wid)
                (signal, task), = alarms(wid).items()
                path = url+'/tasks/'+task
                saved = item(client, path, signal)['smoke_regions']
                if dual:
                    assert [v['kind'] for v in saved] == ['primary', 'primary']
                    # Public boxes are independent of confidence ordering.
                    truth = [[.93095355, .38518875, .94505045, .40445725],
                             [.51330105, .43391205, .53643095, .49015795]]
                    for box in truth:
                        assert sum(_aligned(v['box'], box, .5) for v in saved) == 1
                else:
                    assert [v['kind'] for v in saved] == ['primary','secondary']
                    assert saved[0]['box'][0] > .6 and saved[1]['box'][2] < .4
                temp = tmp_path/'positions.tmp'
                temp.write_text(json.dumps(saved))
                temp.replace(tmp_path/'positions.json')
            engine().dispose()
            assert alarms(wid) == {signal: task}
            if dual:
                assert (tmp_path/'signed').read_text() == task
                with Session(engine()) as db:
                    entry = db.get(IndustryTask, task)
                    assert entry.workspace_id == wid and entry.status == 'in_progress' and entry.accepted_by == actor
            assert item(current.staff, path, signal)['smoke_regions'] == saved
            assert client.get(path+'/frames/'+signal).content == picture
            _ok(change('stop'))
            assert 'smoke_regions' not in item(client, path, signal)
            assert alarms(wid) == {signal: task}
