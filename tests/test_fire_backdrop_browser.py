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


def _decode(destination, name):
    # OpenCV lives in the detector's environment, not in the web service.
    base = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(base), str(base/'src')]
    from scripts.fire_backdrop_check import clips, frames, checked
    source = next(c for c in clips(Path(os.environ['GA_FIRE_BACKDROP_ROOT'])) if c['name']==name)
    checked(source['path'], source['sha'])
    timeline = []
    for index, seconds, jpeg in frames(source):
        if seconds > (7.2 if name == 'vehicle' else 1.34):
            break
        (destination/f'{index}.jpg').write_bytes(jpeg)
        timeline.append([index, seconds])
    print(json.dumps(timeline))


def _browser():
    from playwright.sync_api import expect, sync_playwright
    site, wid, app, username, password, digest, folder, duty = json.load(sys.stdin)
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
            # Check the displayed bytes against the selected source frame.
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
        # Both tasks are still due. Compare from the assigned person's session.
        for width in (1200, 390):
            page = browser.new_page(viewport=dict(width=width,height=830),locale='zh-CN',
                                    timezone_id='Asia/Shanghai')
            page.context.add_cookies([dict(name=k,value=v,url=site) for k,v in duty.items()])
            page.set_default_timeout(9000)
            errors = []
            page.on('pageerror', lambda ex: errors.append(type(ex).__name__))
            page.goto(f'{site}/setup/?view=industry&instance={app}&workspace={wid}')
            bell = page.locator('.ia-alert-toggle')
            expect(bell).to_contain_text('待签收 2')
            expect(bell).to_have_attribute('aria-expanded','true')
            page.locator('.ia-alert-item').filter(has_text='单独核查').click()
            launch = page.locator('.ia-pair-launch')
            expect(launch).to_contain_text('对比上次报警')
            if width == 390:
                expect(launch).to_contain_text('同一火情')
            launch.click()
            compare = page.get_by_role('dialog',name='报警画面对比')
            expect(compare.locator('.ia-pair-pane .ia-thumb img')).to_have_count(2)
            expect(compare.locator('.ia-pair-pane').last).to_contain_text('视野待核')
            digests = compare.locator('.ia-pair-pane .ia-thumb img').evaluate_all("""async imgs => Promise.all(imgs.map(async img => {
                await img.decode();
                const data = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256', data);
                return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
            }))""")
            assert digests[1] == digest and digests[0] != digest
            assert compare.evaluate('e => e.scrollWidth <= e.clientWidth')
            compare.screenshot(path=str(Path(folder)/f'pair-{width}.png'))
            compare.get_by_role('button',name='放大查看较早报警画面').click()
            expect(compare.get_by_role('dialog', name='较早报警画面大图')).to_be_visible()
            compare.get_by_role('button',name='关闭大图').click()
            if width == 1200:
                def lost_reply(route):
                    assert route.request.method == 'POST'
                    assert route.fetch().ok
                    route.abort()
                page.route('**/camera-pairs/*',lost_reply,times=1)
                compare.get_by_role('button',name='同一火情').click()
                compare.get_by_role('button',name='重试保存').click()
                expect(compare.get_by_role('button',name='撤销标记')).to_be_enabled()
                compare.get_by_role('button',name='查看另一次报警').click()
                expect(launch).to_contain_text('对比下次报警')
                expect(launch).to_contain_text('同一火情')
            else:
                compare.get_by_role('button',name='撤销标记').click()
                expect(compare.get_by_role('button',name='不同火情')).to_be_enabled()
                compare.get_by_role('button',name='不同火情').click()
                expect(compare.get_by_role('button',name='撤销标记')).to_be_enabled()
                compare.get_by_role('button',name='关闭对比').click()
                expect(launch).to_contain_text('不同火情')
            expect(bell).to_contain_text('待签收 2')
            assert not errors
            page.close()
        browser.close()


def _after_restart():
    """New backend process, existing PostgreSQL and storage, no pytest fixtures."""
    from sqlalchemy.engine import make_url
    from fastapi.testclient import TestClient
    connection = make_url(os.environ['GA_DATABASE_URL'])
    assert connection.host == '127.0.0.1' and connection.database.startswith('ga_test_')
    from generic_agents.api import app
    wid, path, earlier, later, digest, cookies = json.load(sys.stdin)
    with TestClient(app, cookies=cookies, headers={'X-Workspace-ID':wid}) as client:
        base = path+'/tasks/'
        assert client.get(path+'/alerts').json()['total'] == 2
        for key, peer in ((earlier,later),(later,earlier)):
            detail = client.get(base+key).json()
            assert detail['alert']['waiting']
            relation, = detail['incident_evidence']['camera_pairs']
            assert relation['peer'] == peer and relation['decision'] == 'different'
        result = client.get(base+earlier+'/camera-pairs/'+later).json()
        assert result['decision'] == 'different'
        assert [v['task'] for v in result['items']] == [earlier,later]
        for item in result['items']:
            img = client.get(base+item['task']+'/frames/'+item['frame'])
            assert img.status_code == 200
            assert (sha256(img.content).hexdigest() == digest) == (item['task'] == later)


if __name__ == '__main__':
    if sys.argv[1:] == ['--after-restart']:
        _after_restart()
    elif len(sys.argv) in (2, 3):
        # Existing receipt and onset replays use the original one-argument vehicle sequence.
        _decode(Path(sys.argv[1]), sys.argv[2] if len(sys.argv)==3 else "vehicle")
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
    @pytest.mark.parametrize('name', ['vehicle', 'testpos09.825'])
    def test_changed_background_retains_independent_alarm(client, account, monkeypatch, tmp_path, name):
        decoded = subprocess.check_output([os.environ['GA_SMOKE_PYTHON'], __file__, str(tmp_path), name],
                                          text=True, timeout=30)
        frames = [(index, seconds, (tmp_path/f'{index}.jpg').read_bytes())
                  for index, seconds in json.loads(decoded)]
        startup = name == 'testpos09.825'
        assert len(frames) == (6 if startup else 25) and frames[0][1] == 0
        assert round(frames[-1][1], 6) == (1.333333 if startup else 7.2)
        chunk = 3 if startup else 5

        for station in _station(client, account):
            wid, current, _ = start(client, station)
            url = station[1]
            history = []

            def replay(gateway, channel, deadline, validate, submit):
                # Replace only the source, preserving frame ordinal, PTS and capture cadence.
                began = now()
                for start_at in range(0, len(frames), chunk):
                    batch = Capture()
                    for index, seconds, jpeg in frames[start_at:start_at+chunk]:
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
            expected = [(True,False),(True,True)] if startup else [
                (False,False), (True,False), (False,False), (False,True), (True,True)]
            assert history == expected
            assert row['frame']['signal'] == row['latest']['signal']
            camera, = [v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera']
            assert camera['state']=='view_changed'
            alerts = _ok(client.get(url+'/alerts'))
            assert alerts['total'] == len({item['id'] for item in alerts['items']}) == 2
            changed = next(a for a in alerts['items'] if '单独核查' in a['title'])
            opening = _ok(client.get(url+'/tasks/'+changed['id']))
            evidence = opening['incident_evidence']
            assert evidence['camera_pairs'][0]['direction'] == 'previous'
            photo, = [item for item in evidence['items'] if item.get('frame') == row['frame']['signal']]
            assert photo['triggered'] and photo['use'] == '需补充观测'
            assert '摄像头' not in evidence['fusion']['sources']
            delivered = client.get(url+'/tasks/'+changed['id']+'/frames/'+photo['frame'])
            assert delivered.status_code == 200
            digest = sha256(delivered.content).hexdigest()
            candidates = frames[-3:] if startup else frames[-1:]
            assert digest in {sha256(raw).hexdigest() for _, _, raw in candidates}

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
                duty = client if opening['can_handle'] else station[2].staff
                payload = [site, wid, url.split('/')[-1], account[0], account[1], digest, str(tmp_path),
                           dict(duty.cookies)]
                subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON', sys.executable), __file__],
                               input=json.dumps(payload), text=True, check=True, timeout=115)
                engine().dispose()
                assert current()['requested']
                fresh = _ok(duty.get(url+'/tasks/'+changed['id']))
                assert fresh['incident_evidence']['camera_pairs'][0]['decision'] == 'different'
                assert _ok(duty.get(url+'/alerts'))['total'] == 2
            finally:
                server.should_exit = True
                thread.join(5)
            assert not thread.is_alive()
            engine().dispose()
            before = evidence['camera_pairs'][0]['peer']
            restart = [wid, url, before, changed['id'], digest, dict(duty.cookies)]
            env = dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir))
            subprocess.run([sys.executable,__file__,'--after-restart'],input=json.dumps(restart),
                           env=env,text=True,check=True,timeout=45)
