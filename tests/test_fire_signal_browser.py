"""Opt-in local archive replay. Isolated PostgreSQL, production inference and browser."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


def _browser():
    from playwright.sync_api import sync_playwright
    site, wid, instance, username, password, phase, screenshot = json.load(sys.stdin)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1330,height=840),
                                locale='zh-CN', timezone_id='Asia/Shanghai')
        errors = []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))
        page.set_default_timeout(12000)
        page.goto(f'{site}/setup/?view=industry&instance={instance}&workspace={wid}')
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()

        def button(title):
            return page.get_by_role('button', name=title, exact=True)
        button('智能体管理').wait_for()
        page.reload()
        button('智能体管理').click()
        button('视频值守').click()
        card = page.locator('.iv-camera').first
        state = {'frozen':'疑似冻结','missing':'信号中断', 'returning':'恢复确认中', 'ok':'值守中',
                 'offline':'信号中断', 'live':'正在取流'}[phase]
        card.get_by_text(state, exact=True).wait_for()
        if phase in ('missing', 'offline'):
            assert '未收到现场画面' in card.inner_text()
            assert '未达告警线' not in card.inner_text()
            assert '值守画面' not in card.inner_text()
        if phase == 'live':
            assert '信号中断' not in card.inner_text() and '恢复确认中' not in card.inner_text()
        if phase == 'frozen':
            assert '画面可能冻结' in card.inner_text()
        card.screenshot(path=screenshot)
        if phase not in ('ok', 'offline', 'live'):
            button('立即复查').click()
            button('复查已安排').wait_for()
        assert not errors
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.models import now
    from tests.test_industry_video import _station,worker,engine

    @pytest.mark.skipif(not os.getenv('GA_FIRE_WORKBENCH_IMAGES'), reason='Requires archived camera files')
    def test_browser_recovery(tmp_path, client, account, monkeypatch):
        captures = (
            ('missing','lost.jpg','0e2378e5426e983855f087e677096eb37527c0c7983ab0b724a98f8b89c0e898'),
            ('returning','restored0.jpg','8b236b6f7fedcdcef8d45a4099024d4ab4db885c71ff7a5bff272a1ac6976e24'),
            ('ok','restored1.jpg','779575b0044d9fcb6ea5639c379b938ea74a98251322ffea2babf473735edf05'))
        root = Path(os.environ['GA_FIRE_WORKBENCH_IMAGES'])
        python = os.getenv('GA_PLAYWRIGHT_PYTHON',sys.executable)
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
            port = server.servers[0].sockets[0].getsockname()[1]
            site = f'http://127.0.0.1:{port}'
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            for wid,url,current,_,_ in _station(client,account):
                for phase,name,digest in captures:
                    jpeg = (root/name).read_bytes()
                    assert sha256(jpeg).hexdigest() == digest
                    monkeypatch.setattr(worker,'capture',lambda *args: [(now(),jpeg)])
                    assert worker.watch_once(wid)
                    engine().dispose()
                    row = current()
                    assert row['latest'].get('signal_status','ok') == phase
                    if phase == 'missing':
                        assert not row['frame']
                    if phase == 'returning':
                        time.sleep(10)  # Server recheck interval
                    payload = [site,wid,url.split('/')[-1],account[0],account[1],
                               phase,str(tmp_path/(phase+'.png'))]
                    subprocess.run([python,__file__],input=json.dumps(payload),
                                   text=True,check=True,timeout=60)
                    assert bool(current().get('requested')) == (phase!='ok')
        finally:
            server.should_exit = True
            thread.join(5)

    @pytest.mark.skipif(not os.getenv("GA_FIRE_STRIP_IMAGES"), reason="Requires pinned development frames")
    def test_recheck_on_ticking_strip(tmp_path,client,account,monkeypatch):
        from datetime import timedelta
        import shutil
        folder=Path(os.environ["GA_FIRE_STRIP_IMAGES"])
        raw=(folder/"source.json").read_bytes()
        assert sha256(raw).hexdigest()=="c7760b327a5fe85f04b3e6709851233e144dad7f3e97af8bd636882e4352b103"
        packets={n:(t,pin) for n,t,pin in json.loads(raw)["packet"]}
        photos={}
        for n in (289,290,291,296):
            photo=(folder/f"{n}.jpg").read_bytes()
            assert sha256(photo).hexdigest()==packets[n][1]
            photos[n]=photo
        python=os.environ.get("GA_PLAYWRIGHT_PYTHON",sys.executable)
        server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=0,log_level="warning",lifespan="off",access_log=False))
        thread=threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site=f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
            monkeypatch.setattr(settings(),"allowed_origins",site)
            for wid,url,current,_,_ in _station(client,account):
                for phase in ("frozen","ok"):
                    def capture(*args):
                        if phase=="ok":
                            return [(now(),photos[296])]
                        # Recreate the intervals actually printed in the source.
                        start=now()
                        time.sleep(4.10)
                        return [(start+timedelta(seconds=dt),photos[n]) for n,dt in ((289,0),(290,2.83),(291,4.10))]
                    monkeypatch.setattr(worker,"capture",capture)
                    assert worker.watch_once(wid)
                    engine().dispose()
                    row=current()
                    assert not row["issue"]
                    assert row["latest"].get("camera_fault")==("frozen" if phase=="frozen" else None)
                    screenshot=tmp_path/(phase+".png")
                    payload=[site,wid,url.split("/")[-1],account[0],account[1],phase,str(screenshot)]
                    subprocess.run([python,__file__],input=json.dumps(payload),text=True,check=True,timeout=65)
                    engine().dispose()
                    assert bool(current().get("requested")) == (phase=="frozen")
                    if target:=os.getenv("GA_FIRE_STRIP_SCREENSHOTS"):
                        shutil.copyfile(screenshot,Path(target)/screenshot.name)
        finally:
            server.should_exit=True
            thread.join(5)
