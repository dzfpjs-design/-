"""Opt-in FIRESENSE replay through the real local detector, database and workbench."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


def _decode(destination):
    # OpenCV lives in the detector's environment, not in the web service.
    base = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(base), str(base/'src')]
    from scripts.fire_backdrop_check import clips, frames, checked
    source = next(c for c in clips(Path(os.environ['GA_FIRE_BACKDROP_ROOT'])) if c['name']=='vehicle')
    checked(source['path'], source['sha'])
    timeline = []
    for index, seconds, jpeg in frames(source):
        if seconds > 7.2:
            break
        (destination/f'{index}.jpg').write_bytes(jpeg)
        timeline.append([index, seconds])
    print(json.dumps(timeline))


def _browser():
    from playwright.sync_api import expect, sync_playwright
    site, wid, app, username, password, digest, folder = json.load(sys.stdin)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (1330, 390):
            page = browser.new_page(viewport=dict(width=width, height=840), locale='zh-CN',
                                    timezone_id='Asia/Shanghai')
            errors = []
            page.on('pageerror', lambda ex: errors.append(type(ex).__name__))
            page.set_default_timeout(12000)
            page.goto(f'{site}/setup/?view=industry&instance={app}&workspace={wid}')
            page.locator('input[autocomplete=username]').fill(username)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            bell = page.locator('.ia-alert-toggle')
            bell.wait_for()
            page.reload()
            expect(bell).to_contain_text('待签收 2')
            # First delivery opens the urgent inbox automatically.
            expect(bell).to_have_attribute('aria-expanded', 'true')
            titles = page.locator('.ia-alert-item b')
            expect(titles).to_have_count(2)
            assert sum('单独核查' in title for title in titles.all_inner_texts()) == 1
            page.locator('.ia-inbox').screenshot(path=str(Path(folder)/f'alerts-{width}.png'))
            bell.click()
            manage = page.get_by_role('button', name='智能体管理', exact=True)
            manage.click()
            page.get_by_role('button', name='视频值守', exact=True).click()
            card = page.locator('.iv-camera').first
            expect(card.get_by_text('视野待核', exact=True)).to_be_visible()
            result = card.locator('.iv-result')
            expect(result.locator('.iv-alarm')).to_contain_text('疑似烟雾')
            expect(result).to_contain_text('请调看其他机位')
            expect(result).not_to_contain_text('未达告警线')
            opener = result.get_by_role('button', name='放大查看值守画面')
            expect(opener).to_be_visible()
            assert opener.bounding_box()['width'] >= 170
            assert card.evaluate('e => e.scrollWidth <= e.clientWidth')
            assert result.inner_text().count('其他机位') == 1
            # Check the displayed bytes against the actual 7.2 s frame.
            assert opener.locator('img').evaluate("""async img => {
                await img.decode();
                const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256', bytes);
                return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
            }""") == digest
            card.screenshot(path=str(Path(folder)/f'watch-{width}.png'))
            opener.click()
            dialog = result.get_by_role('dialog', name='值守画面大图')
            expect(dialog.locator('img')).to_be_visible()
            dialog.get_by_role('button', name='关闭大图').click()
            if width == 1330:
                card.get_by_role('button', name='立即复查', exact=True).click()
            expect(card.get_by_role('button', name='复查已安排', exact=True)).to_be_visible()
            assert not errors
            page.close()
        browser.close()


if __name__ == '__main__':
    if len(sys.argv) == 2:
        _decode(Path(sys.argv[1]))
    else:
        _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.fire_media_clock import Capture
    from generic_agents.models import now
    from tests.test_fire_continuous_watch import start
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_FIRE_BACKDROP_ROOT'), reason='Needs private FIRESENSE archive')
    def test_changed_background_retains_independent_alarm(client, account, monkeypatch, tmp_path):
        decoded = subprocess.check_output([os.environ['GA_SMOKE_PYTHON'], __file__, str(tmp_path)],
                                          text=True, timeout=30)
        frames = [(index, seconds, (tmp_path/f'{index}.jpg').read_bytes())
                  for index, seconds in json.loads(decoded)]
        assert len(frames) == 25 and frames[0][1] == 0 and frames[-1][1] == 7.2
        digest = sha256(frames[-1][2]).hexdigest()

        for station in _station(client, account):
            wid, current, _ = start(client, station)
            url = station[1]
            history = []

            def replay(gateway, channel, deadline, validate, submit):
                # Replace only the source, preserving frame ordinal, PTS and capture cadence.
                began = now()
                for start_at in range(0, len(frames), 5):
                    batch = Capture()
                    for index, seconds, jpeg in frames[start_at:start_at+5]:
                        batch.append((began+timedelta(seconds=seconds), jpeg))
                        batch.media.append((round(seconds*1e6), index+1))
                    time.sleep(max(0, (batch[-1][0]-now()).total_seconds()))
                    validate()
                    submit(batch)
                    item = current()['latest']
                    history.append((item['alarm'], item.get('last_view_changed', False)))
                    if item.get('signal'):
                        process(wid)

            monkeypatch.setattr(worker, 'read_segment', replay)
            assert worker.watch_once(wid)
            engine().dispose()
            row = current()
            assert not row['issue'] and not row['streaming']
            assert history == [(False,False), (True,False), (False,False), (False,True), (True,True)]
            assert row['frame']['signal'] == row['latest']['signal']
            camera, = [v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera']
            assert camera['state']=='view_changed'
            alerts = _ok(client.get(url+'/alerts'))
            assert alerts['total'] == len({item['id'] for item in alerts['items']}) == 2
            changed = next(a for a in alerts['items'] if '单独核查' in a['title'])
            evidence = _ok(client.get(url+'/tasks/'+changed['id']))['incident_evidence']
            photo, = [item for item in evidence['items'] if item.get('frame') == row['frame']['signal']]
            assert photo['triggered'] and photo['use'] == '需补充观测'
            assert '摄像头' not in evidence['fusion']['sources']

            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                                   lifespan='off', access_log=False))
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.05)
                assert server.started
                site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
                monkeypatch.setattr(settings(), 'allowed_origins', site)
                payload = [site, wid, url.split('/')[-1], account[0], account[1], digest, str(tmp_path)]
                subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON', sys.executable), __file__],
                               input=json.dumps(payload), text=True, check=True, timeout=80)
                engine().dispose()
                assert current()['requested']
            finally:
                server.should_exit = True
                thread.join(5)
