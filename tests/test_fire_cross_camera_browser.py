"""Two active watch grants, real local models, isolated replay and a fresh API process."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

# Two previously opened HPWREN views. The common label cannot establish a common fire.
MEDIA = [
    ('bd62d8d0ddc5b8de832fd792bc32771b4e55ab4dc3585b379af3d6504ce09045',
     'f1ef61196bf83be860c25fc9b8a57d78b9e4be10172a32c3d527cef9bfa7340a'),
    ('af386ae7a4cd9b1276ec62203874643773fc3bd34cd8463eb156c5acb22e47ad',
     'cd94a2b5cb31b516db4202b7f2964ee324b0546eb5bf63cad3d1b249c5d12b91'),
]


def isolated():
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host=='127.0.0.1' and db.database.startswith('ga_test_')


def restart():
    isolated()
    from generic_agents.api import app
    from fastapi.testclient import TestClient
    wid,base,first,second,cookies = json.load(sys.stdin)
    with TestClient(app,cookies=cookies,headers={'X-Workspace-ID':wid}) as client:
        for own,peer in ((first,second),(second,first)):
            task = client.get(base+own).json()
            assert task['alert']['waiting']
            pair, = task['incident_evidence']['camera_pairs']
            assert pair['cross_camera'] and pair['decision']=='different' and pair['peer']==peer
        relation = client.get(base+first+'/camera-pairs/'+second).json()
        assert relation['decision']=='different' and len(relation['items'])==2
        for item,(_,pin) in zip(relation['items'],reversed(MEDIA)):
            path = base+item['task']+'/frames/'+item['frame']
            assert sha256(client.get(path).content).hexdigest()==pin


def browser_test():
    from playwright.sync_api import sync_playwright,expect
    site,wid,instance,cookies,output = json.load(sys.stdin)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (1280,390):
            page = browser.new_page(viewport=dict(width=width,height=840),locale='zh-CN',timezone_id='Asia/Shanghai')
            page.context.add_cookies([dict(name=k,value=v,url=site) for k,v in cookies.items()])
            page.set_default_timeout(9500)
            errors = []
            page.on('pageerror',lambda error: errors.append(type(error).__name__))
            page.goto(f'{site}/setup/?view=industry&instance={instance}&workspace={wid}')
            bell = page.locator('.ia-alert-toggle')
            expect(bell).to_contain_text('待签收 2')
            expect(bell).to_have_attribute('aria-expanded','true')
            page.locator('.ia-alert-item').filter(has_text='单独核查').click()
            launch = page.locator('.ia-pair-launch')
            expect(launch).to_contain_text('其他机位')
            if width==390:
                expect(launch).to_contain_text('同一火情')
            launch.click()
            compare = page.get_by_role('dialog',name='报警画面对比')
            expect(compare).to_contain_text('西山摄像头')
            photos = compare.locator('.ia-pair-pane .ia-thumb img')
            expect(photos).to_have_count(2)
            digests = photos.evaluate_all("""async imgs => Promise.all(imgs.map(async img => {
                await img.decode();
                const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
                const sha = await crypto.subtle.digest('SHA-256', bytes);
                return Array.from(new Uint8Array(sha),n=>n.toString(16).padStart(2,'0')).join('');
            }))""")
            assert sorted(digests)==sorted(v for _,v in MEDIA)
            assert compare.evaluate('e=>e.scrollWidth<=e.clientWidth+1 && e.getBoundingClientRect().right<=innerWidth+1')
            compare.screenshot(path=str(Path(output)/f'pair-{width}.png'))
            for kind in ('当前报警','其他机位报警'):
                compare.get_by_role('button',name='放大查看'+kind+'画面').click()
                preview = page.get_by_role('dialog',name=kind+'画面大图')
                expect(preview).to_be_visible()
                expect(preview.locator('.ia-smoke-map')).to_be_visible()
                preview.get_by_role('button',name='报警位置').click()
                expect(preview.locator('.ia-smoke-box').first).to_be_visible()
                expect(preview.locator('.ia-smoke-box').first).to_be_in_viewport()
                preview.get_by_role('button',name='恢复全图').click()
                preview.get_by_role('button',name='隐藏标记').click()
                expect(preview.locator('.ia-smoke-box')).to_have_count(0)
                preview.get_by_role('button',name='关闭大图').click()
                expect(preview).not_to_be_visible()
            undo = compare.get_by_role('button',name='撤销标记')
            if width==390:
                undo.click()
            decision = '同一火情' if width==1280 else '不同火情'
            compare.get_by_role('button',name=decision,exact=True).click()
            expect(undo).to_be_enabled()
            compare.get_by_role('button',name='关闭对比').click()
            expect(launch).to_contain_text(decision)
            expect(bell).to_contain_text('待签收 2')
            assert not errors
            page.close()
        browser.close()


if __name__=='__main__':
    restart() if sys.argv[1:]==['--restart'] else browser_test()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from tests.test_industry_video import _station,engine
    from tests.test_fire_cross_camera import two_sources

    @pytest.mark.skipif(not os.getenv('GA_CROSS_CAMERA_ROOT'),reason='Requires archived media and local models')
    def test_independent_sources_and_browser_decisions(client,account,monkeypatch):
        isolated()
        frames = []
        for digest,pin in MEDIA:
            path = Path(os.environ['GA_FIRE_TUNE'])/'data/timeline'/(digest+'.watch.jpg')
            data = path.read_bytes()
            assert sha256(data).hexdigest()==pin
            frames.append(data)
        with contextmanager(_station)(client,account) as station:
            wid,url = station[:2]
            duty,base,first,second,_ = two_sources(client,station,monkeypatch,frames,reverse=True)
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
                payload = [site,wid,url.split('/')[-1],dict(duty.cookies),os.environ['GA_CROSS_CAMERA_ROOT']]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(payload),
                               text=True,check=True,timeout=95)
            finally:
                server.should_exit = True
                thread.join(5)
            assert not thread.is_alive()
            engine().dispose()
            subprocess.run([sys.executable,__file__,'--restart'],
                input=json.dumps([wid,base,first,second,dict(duty.cookies)]),text=True,check=True,timeout=45,
                env=dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir)))
