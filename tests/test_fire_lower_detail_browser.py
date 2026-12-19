"""A real fog frame must keep its alarm without confirming the incident."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

DIGEST = 'd3a0d0b87e0a59c8e9cf6694bc4eb869af31836779800c7794faa0b04b2d1d6b'
DETAIL = '清晰细节集中在画面下部'


def browser():
    from playwright.sync_api import expect, sync_playwright

    url, username, password, folder, digest = json.load(sys.stdin)
    limited = digest == DIGEST
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        page = chrome.new_page(viewport={'width': 807, 'height': 636}, locale='zh-CN', timezone_id='Asia/Shanghai')
        errors = []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))
        page.set_default_timeout(10000)
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        bell = page.locator('.ia-alert-toggle')
        bell.wait_for()
        page.reload()
        expect(bell).to_contain_text('待签收 1')
        expect(bell).to_have_attribute('aria-expanded', 'true')
        page.locator('.ia-alert-item').click()
        observations = page.locator('.ia-incident-evidence .ia-observations')
        if limited:
            expect(observations).to_contain_text(DETAIL)
            expect(observations).to_contain_text('烟雾评分 56.3%')
            expect(observations).not_to_contain_text('0.563')
            expect(observations).to_contain_text('需补充观测')
        else:
            expect(observations).to_contain_text('烟雾评分 59.3%')
            expect(observations).not_to_contain_text(DETAIL)
        expect(observations).to_contain_text('关联告警')
        observations.screenshot(path=str(Path(folder) / 'observations.png'))
        page.goto(url)
        if bell.get_attribute('aria-expanded') == 'true':
            bell.click()
        page.get_by_role('button', name='智能体管理', exact=True).click()
        page.get_by_role('button', name='视频值守', exact=True).click()
        card = page.locator('.iv-camera').first
        result = card.locator('.iv-result')
        expect(result.locator('.iv-alarm')).to_contain_text('疑似烟雾')
        if limited:
            expect(card.get_by_text('视野受限', exact=True)).to_be_visible()
            expect(result).to_contain_text(DETAIL + '，请调看其他机位')
            assert result.inner_text().count('其他机位') == 1
        else:
            expect(result).to_contain_text('59.3%')
            expect(card).not_to_contain_text('视野受限')
        image = result.get_by_role('button', name='放大查看值守画面').locator('img')
        expect(image).to_be_visible()
        assert image.evaluate("""async img => {
            await img.decode();
            const data = await (await fetch(img.currentSrc)).arrayBuffer();
            const hash = await crypto.subtle.digest('SHA-256', data);
            return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
        }""") == digest
        for width in (807, 390):
            page.set_viewport_size({'width': width, 'height': 700})
            expect(result).to_be_visible()
            assert card.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
            card.screenshot(path=str(Path(folder) / f'watch-{width}.png'))
        image.click()
        dialog = result.get_by_role('dialog', name='值守画面大图')
        expect(dialog.locator('img')).to_be_visible()
        if limited:
            expect(dialog.locator('.iv-focus-box')).to_have_count(0)
            expect(dialog.get_by_role('button', name='放大疑点')).to_have_count(0)
            dialog.get_by_role('button', name='放大画面').click()
            expect(dialog.locator('.iv-focus')).to_have_attribute('data-scale', '2')
            expect(dialog.locator('.iv-focus-box')).to_have_count(0)
            expect(dialog.locator('.iv-watch-caption')).to_be_in_viewport()
            assert dialog.locator('img').get_attribute('src') == image.get_attribute('src')
            page.screenshot(path=str(Path(folder) / 'manual.png'))
        dialog.get_by_role('button', name='关闭大图').click()
        assert not errors
        chrome.close()


if __name__ == '__main__':
    browser()
else:
    import pytest
    from generic_agents.models import now
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_fire_hint_browser import _workbench
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_FOG_RESEARCH', 'GA_PLAYWRIGHT_PYTHON',
                                                       'GA_SMOKE_PYTHON')), reason='Requires GWFP and local models')
    def test_fog_alarm_on_the_desk(client, account, monkeypatch, tmp_path):
        path = Path(os.environ['GA_FIRE_FOG_RESEARCH']) / 'fog' / '20240712_sclm-s-mobo-c_Q7'
        raw = (path / '179.jpg').read_bytes()
        assert sha256(raw).hexdigest() == DIGEST

        def capture(gateway, channel, validate, seconds):
            validate()
            return [(now(), raw)]

        monkeypatch.setattr(worker, 'capture', capture)
        for active in _station(client, account):
            wid, url, current, change, _ = active
            assert worker.watch_once(wid)
            process(wid)
            engine().dispose()
            row = current()
            assert row['latest']['alarm'] and row['latest']['visibility'] == 'limited'
            signal = row['frame']['signal']
            assert signal == row['latest']['signal']
            photo = url + '/video-watch/' + row['grant_id'] + '/frame/' + signal
            assert client.get(photo).content == raw
            task, = _ok(client.get(url + '/tasks'))['items']
            detail = url + '/tasks/' + task['id']

            def check():
                evidence = _ok(client.get(detail))['incident_evidence']
                item, = [r for r in evidence['items'] if r.get('frame') == signal]
                assert item['origin'] and item['triggered'] and item['verdict'] == 'alarm'
                assert item['use'] == '需补充观测' and item['picture_issue'] == DETAIL
                assert '摄像头' not in evidence['fusion']['sources']

            check()
            with _workbench(active, monkeypatch) as desk:
                data = [desk, account[0], account[1], str(tmp_path), DIGEST]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps(data),
                               text=True, check=True, timeout=70)
            engine().dispose()
            check()
            # Simulate the next successful check with a different clear frame
            # from the same video, without changing the original evidence.
            raw = (path / '0.jpg').read_bytes()
            assert sha256(raw).hexdigest() == '735524e9dbba6f2aa71b84dfa5da0face7db033e5f2d7ce48493d3fb5a729184'
            _ok(change('check'))
            assert worker.watch_once(wid)
            engine().dispose()
            latest = current()['latest']
            assert not latest['alarm'] and not latest.get('lower_detail_only')
            assert latest.get('visibility') not in ('limited', 'unknown', 'partial')
            check()

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_FOG_RESEARCH', 'GA_PLAYWRIGHT_PYTHON',
                                                       'GA_SMOKE_PYTHON', 'GA_VIDEO_DECODER_PYTHON')),
                        reason='Requires the original video, decoder and local models')
    def test_rotated_video_alarm_after_database_reload(client, account, monkeypatch, tmp_path):
        folder = Path(os.environ['GA_FIRE_FOG_RESEARCH']) / '补充无明火烟雾'
        source = (folder / 'archive_stationary_Q3' / 'video.mp4').read_bytes()
        assert sha256(source).hexdigest() == '556a1f1eed70312e41253d9717080fd224fbe79255190eda377d6e65269fc17a'
        raw = subprocess.check_output([os.environ['GA_VIDEO_DECODER_PYTHON'], '-c', """
import av, io, sys
from generic_agents.instance_live_video_runner import picture
with av.open(io.BytesIO(sys.stdin.buffer.read()), mode='r', format='mp4',
             options={'protocol_whitelist': 'pipe'}) as container:
    stream, = container.streams.video
    stream.thread_count = 2
    frame = next(f for i, f in enumerate(container.decode(stream)) if i == 105)
    assert frame.rotation == -180
    sys.stdout.buffer.write(picture(frame))
"""], input=source, timeout=30)
        digest = sha256(raw).hexdigest()
        assert digest == 'e8323813295a08ba4de16f088d61e3eef60a89e944f4595d49476f77ef80f4d3'

        def capture(gateway, channel, validate, seconds):
            validate()
            return [(now(), raw)]

        monkeypatch.setattr(worker, 'capture', capture)
        for active in _station(client, account):
            wid, url, current, _, _ = active
            assert worker.watch_once(wid)
            process(wid)
            engine().dispose()
            row = current()
            assert row['latest']['alarm'] and not row['latest'].get('lower_detail_only')
            signal = row['frame']['signal']
            task, = _ok(client.get(url + '/tasks'))['items']
            detail = url + '/tasks/' + task['id']
            with _workbench(active, monkeypatch) as desk:
                data = [desk, account[0], account[1], str(tmp_path), digest]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps(data),
                               text=True, check=True, timeout=70)
            engine().dispose()
            evidence = _ok(client.get(detail))['incident_evidence']
            item, = [r for r in evidence['items'] if r.get('frame') == signal]
            assert item['origin'] and item['triggered'] and not item.get('picture_issue')
            assert client.get(detail + '/frames/' + signal).content == raw
