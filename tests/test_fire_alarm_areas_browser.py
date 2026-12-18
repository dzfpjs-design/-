"""Opt-in isolated replay with the deployment decoder, model worker, database and browser."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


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
        for width, height in [(1280, 840), (390, 680)]:
            if width == 390:
                page.set_viewport_size(dict(width=width, height=height))
                page.reload()
                expect(bell).to_contain_text('待签收 1', timeout=12000)
            # On reload the desk may restore the selected task and fold
            # the alert list once loading is complete.
            count = page.locator('.ia-smoke-count')
            ready = page.locator('section.ia-inbox button.ia-alert-item:enabled')
            expect(count.or_(ready).first).to_be_visible(timeout=12000)
            if not count.is_visible():
                expect(card).to_have_count(1)
                ready.click(timeout=6000)
            expect(count).to_be_visible(timeout=12000)
            page.get_by_role('button', name='放大查看摄像头画面', exact=True).click()
            dialog = page.get_by_role('dialog', name='摄像头画面大图')
            img = dialog.locator('.ia-smoke-map img')
            expect(img).to_be_visible()
            digest = img.evaluate("""async img => {
                const data = await (await fetch(img.src)).arrayBuffer();
                return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
                                  b => b.toString(16).padStart(2, '0')).join('');
            }""")
            assert digest == metadata['sha']
            expect(dialog.locator('.ia-smoke-box')).to_have_count(2)
            expected = json.loads((folder/'positions.json').read_bytes())
            image = img.bounding_box()
            for kind, xy in expected.items():
                pos = dialog.locator(f'.ia-smoke-box[data-kind="{kind}"]').bounding_box()
                assert abs(pos['x'] - image['x'] - xy[0]*image['width']) < 1.5
                assert abs(pos['y'] - image['y'] - xy[1]*image['height']) < 1.5
                assert abs(pos['width'] - (xy[2]-xy[0])*image['width']) < 1.5
                assert abs(pos['height'] - (xy[3]-xy[1])*image['height']) < 1.5
            dialog.screenshot(path=folder/f'areas-{width}.png')
            primary = dialog.get_by_role('button', name='报警位置', exact=True)
            second = dialog.get_by_role('button', name='另一处疑点', exact=True)
            for button, kind in [(primary,'primary'), (second,'secondary')]:
                button.click()
                expect(button).to_have_attribute('aria-pressed', 'true')
                marker = dialog.locator(f'.ia-smoke-box[data-kind="{kind}"]')
                expect(marker).to_be_in_viewport()
                full = marker.bounding_box()
                xy = expected[kind]
                assert full['width'] > image['width']*(xy[2]-xy[0])*1.8
                assert full['height'] > image['height']*(xy[3]-xy[1])*1.8
            dialog.screenshot(path=folder/f'second-{width}.png')
            dialog.get_by_role('button', name='隐藏标记').click()
            expect(dialog.locator('.ia-smoke-box')).to_have_count(0)
            expect(second).to_have_attribute('aria-pressed', 'true')
            dialog.get_by_role('button', name='显示标记').click()
            expect(dialog.locator('.ia-smoke-box')).to_have_count(2)
            dialog.get_by_role('button', name='恢复全图').click()
            expect(second).to_have_attribute('aria-pressed', 'false')
            assert abs(img.bounding_box()['width']-image['width']) < 1
            dialog.get_by_role('button', name='关闭大图').click()
        assert not errors
        browser.close()


if __name__ == '__main__':
    preview()
else:
    import pytest
    from generic_agents.db import engine
    from generic_agents.models import now
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_continuity import alarms
    from tests.test_fire_alarm_areas import item
    from tests.test_industry_video import _station, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Requires private paired camera data')
    def test_paired_real_detections_after_login_and_reload(client, account, monkeypatch, tmp_path):
        raw = (Path(os.environ['GA_FIRE_RESEARCH'])/'弱烟原幅-1218/sequence-68/00004.jpg').read_bytes()
        assert sha256(raw).hexdigest() == '9184e7b90b7c14a8bc96d50c4611c544770871db6685cded0ccae9165ee41734'
        picture = subprocess.check_output([os.environ['GA_VIDEO_DECODER_PYTHON'], '-c', """
from generic_agents.instance_live_video_runner import picture
from PIL import Image
import av, io, sys
image = Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB')
sys.stdout.buffer.write(picture(av.VideoFrame.from_image(image)))
"""], input=raw, timeout=20)
        monkeypatch.setattr(worker, 'capture', lambda *args: [(now(), picture)])
        for station in _station(client, account):
            wid, url, current, change, _ = station
            metadata = dict(sha=sha256(picture).hexdigest())
            with _duty_browser(client, account, station, monkeypatch, tmp_path,
                               viewer=__file__, late=metadata):
                assert worker.watch_once(wid) and not current()['issue']
                process(wid)
                (signal, task), = alarms(wid).items()
                path = url+'/tasks/'+task
                saved = item(client, path, signal)['smoke_regions']
                assert [v['kind'] for v in saved] == ['primary','secondary']
                assert saved[0]['box'][0] > .6 and saved[1]['box'][2] < .4
                (tmp_path/'positions.json').write_text(json.dumps({v['kind']:v['box'] for v in saved}))
            engine().dispose()
            assert alarms(wid) == {signal: task}
            assert item(current.staff, path, signal)['smoke_regions'] == saved
            assert client.get(path+'/frames/'+signal).content == picture
            _ok(change('stop'))
            assert 'smoke_regions' not in item(client, path, signal)
