"""Isolated two-camera replay of the HPWREN 94 Fire. Never target a working instance."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4


# Previously evaluated H.264 extracts, 2019-05-29, lp-s and om-n, 30 seconds apart.
# The test fixes neither site geometry nor field performance. Only the media are real.
PINS = (
    ('bd62d8d0ddc5b8de832fd792bc32771b4e55ab4dc3585b379af3d6504ce09045',
     'f1ef61196bf83be860c25fc9b8a57d78b9e4be10172a32c3d527cef9bfa7340a'),
    ('82e242881b55db5cba6f834e8237dc1c363b2c3f00e6f44a16762dc703b11120',
     '5ff52bb71c5bfe130a08fb6ad31ad411498bf6eb5f32c24ffa6a4322ade2cb72'),
)


def _restart():
    from sqlalchemy.engine import make_url
    from fastapi.testclient import TestClient
    database = make_url(os.environ['GA_DATABASE_URL'])
    assert database.host=='127.0.0.1' and database.database.startswith('ga_test_')
    from generic_agents.api import app
    wid, path, urls, cookies, revoked = json.load(sys.stdin)
    with TestClient(app,cookies=cookies,headers={'X-Workspace-ID':wid}) as client:
        items = client.get(path).json()['incident_evidence']['items']
        assert any(r.get('supplement') for r in items) != revoked
        for i,url in enumerate(urls):
            response = client.get(url)
            if i and revoked:
                assert response.status_code==404
            else:
                assert response.status_code==200 and sha256(response.content).hexdigest()==PINS[i][1]


def _browser():
    from playwright.sync_api import sync_playwright, expect
    site,wid,instance,cookies,folder,targets = json.load(sys.stdin)

    def photo_pin(img):
        expect(img).to_be_visible()
        return img.evaluate("""async img => {
            await img.decode();
            const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
            const digest = await crypto.subtle.digest('SHA-256',bytes);
            return Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('');
        }""")

    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (1330,390):
            page = browser.new_page(viewport=dict(width=width,height=840),locale='zh-CN',
                                    timezone_id='Asia/Shanghai')
            page.context.add_cookies([dict(name=k,value=v,url=site) for k,v in cookies.items()])
            page.set_default_timeout(9500)
            errors = []
            page.on('pageerror',lambda exc:errors.append(type(exc).__name__))
            page.goto(f'{site}/setup/?view=industry&instance={instance}&workspace={wid}')
            for check_reload in (False,True):
                if check_reload:
                    page.reload()
                bell = page.locator('.ia-alert-toggle')
                expect(bell).to_contain_text('待签收 1')
                if not check_reload:
                    expect(bell).to_have_attribute('aria-expanded','true')
                    page.locator('.ia-alert-item').first.click()
                section = page.locator('.ia-camera-views')
                expect(section).to_contain_text('东坡摄像头')
                expect(section).to_contain_text('补拍画面')
                expect(section).to_contain_text('烟雾评分')
                expect(section).to_contain_text('相隔 30 秒')
                photos = section.locator('.ia-thumb img')
                expect(photos).to_have_count(2)
                assert [photo_pin(photos.nth(i)) for i in range(2)]==[pin for _,pin in PINS]
                assert section.evaluate('e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1')
                if check_reload:
                    break
                section.screenshot(path=str(Path(folder)/f'camera-{width}.png'))
                camera = page.get_by_role('group',name='按来源核对').locator('button').filter(has_text='摄像头')
                # Follow the supplement first, then return to the original alarm.
                for i in (1,0):
                    position,frame = targets[i]
                    if camera.get_attribute('aria-expanded')!='true':
                        camera.click()
                    page.locator('.ia-source-detail > button').nth(position).click()
                    target = f'[data-review-frame="{frame}"]'
                    expect(section.locator(target+':focus, '+target+' .ia-camera-observation:focus')).to_have_count(1)
                    assert photo_pin(section.locator(target+' .ia-thumb img'))==PINS[i][1]
                for kind in ('摄像头画面','补拍画面'):
                    section.get_by_role('button',name='放大查看'+kind).click()
                    dialog = page.get_by_role('dialog',name=kind+'大图')
                    expect(dialog).to_be_visible()
                    dialog.get_by_role('button',name='关闭大图').click()
                    expect(dialog).not_to_be_visible()
            assert not errors
            page.close()
        browser.close()


if __name__=='__main__':
    if sys.argv[1:]==['--restart']:
        _restart()
    else:
        _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.models import now
    from tests.test_industry_video import _station,engine,process,worker
    from tests.test_fire_other_view import opening,withdraw
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_FIRE_OTHER_VIEW'),reason='Requires pinned video extracts and local detector')
    def test_review_two_cameras_and_revoke(client,account,monkeypatch):
        from sqlalchemy.engine import make_url
        database = make_url(os.environ['GA_DATABASE_URL'])
        assert database.host=='127.0.0.1' and database.database.startswith('ga_test_')
        folder = Path(os.environ['GA_FIRE_OTHER_VIEW'])
        media = Path(os.environ['GA_FIRE_TUNE'])/'data/timeline'
        pictures = []
        for key,pin in PINS:
            raw = (media/(key+'.watch.jpg')).read_bytes()
            assert sha256(raw).hexdigest()==pin
            pictures.append(raw)
        with contextmanager(_station)(client,account) as station:
            wid,url,current,_,_ = station
            result, = worker.infer([(now(),pictures[0])],dict(scope_id=wid,source_id=str(uuid4()),
                                   view_id='b'*64,threshold=.5),worker.models())
            assert result['alarm'] and result['smoke_probability']>.8
            task = opening(client,station,pictures[0],result['smoke_probability'])
            original, = [r for r in _ok(client.get(task))['incident_evidence']['items'] if r.get('origin')]
            from datetime import datetime
            # Preserve the external time offset, without ever backdating a grant.
            elapsed = (now()-datetime.fromisoformat(original['observed_at'])).total_seconds()
            time.sleep(max(0,30-elapsed))
            monkeypatch.setattr(worker,'capture',lambda *args:[(now(),pictures[1])])
            assert worker.watch_once(wid)
            process(wid)
            case = _ok(client.get(task))
            duty = client if case['can_handle'] else current.staff
            evidence = _ok(duty.get(task))['incident_evidence']
            items = evidence['items']
            first, = [r for r in items if r.get('origin')]
            second, = [r for r in items if r.get('supplement')]
            assert not second['triggered'] and second['coverage']=='inside'
            urls = [task+'/frames/'+entry['frame'] for entry in (first,second)]
            camera, = [c for c in evidence['fusion']['channels'] if c['name']=='摄像头']
            targets = [(camera['items'].index(items.index(entry)),entry['frame']) for entry in (first,second)]
            server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning',
                                                   lifespan='off',access_log=False))
            thread = threading.Thread(target=server.run,daemon=True)
            thread.start()
            try:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.05)
                assert server.started
                site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
                monkeypatch.setattr(settings(),'allowed_origins',site)
                payload = [site,wid,url.rsplit('/',1)[1],dict(duty.cookies),str(folder),targets]
                subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON',sys.executable),__file__],
                               input=json.dumps(payload),text=True,check=True,timeout=95)
            finally:
                server.should_exit = True
                thread.join(5)
            assert not thread.is_alive()
            for revoked in (False,True):
                if revoked:
                    withdraw(client,station)
                engine().dispose()
                restart = [wid,task,urls,dict(duty.cookies),revoked]
                subprocess.run([sys.executable,__file__,'--restart'],input=json.dumps(restart),
                               env=dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir)),
                               text=True,check=True,timeout=45)
