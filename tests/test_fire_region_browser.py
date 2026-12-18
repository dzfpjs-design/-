"""Replay one archived faint plume through real model inference, review and storage."""
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import threading
import time

PHOTO = 'c711ff3548ff847065dbae2c535676a1e6cac4196be4e769ca0592ab2f13798b.jpg'
DIGEST = '50b08e1f4bfc0b9641467b85725359ceef8f116c019075d1b983f0b8e360b2aa'
BOX = [.3113673,.5002285,.3321007,.5192075]


def _browser():
    from playwright.sync_api import sync_playwright
    host, wid, instance, user, password, phase, destination = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1366 if phase=='mark' else 807,
                                              height=860 if phase=='mark' else 636),locale='zh-CN')
        page.set_default_timeout(9000)
        errors = []
        page.on('pageerror', lambda err: errors.append(type(err).__name__))
        def button(name, node=page):
            return node.get_by_role('button',name=name,exact=True)
        def press(text):
            page.get_by_role('button',name=re.compile('^'+text)).first.click()
        page.goto(f'{host}/setup/?view=industry&instance={instance}&workspace={wid}')
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        button('智能体管理').wait_for()
        if phase=='edit':
            page.reload()
        button('智能体管理').click()
        button('视频值守').click()
        press('画面复核与抽查')
        press('未报警抽查')
        if phase=='edit':
            press('已抽查')
            page.locator('.ivr-marked').wait_for()
        page.locator('.ivr-frame .ia-thumb').first.click()
        dialog = page.locator('.ivr-frame dialog[open]')
        canvas = dialog.locator('.ivr-canvas')
        img = canvas.locator('img')
        img.wait_for()
        def draw(box):
            view = img.bounding_box()
            assert abs(view['width']/view['height']-16/9)<.01
            assert abs(canvas.bounding_box()['width']-view['width'])<1
            x,y,w,h = (view[k] for k in ('x','y','width','height'))
            page.mouse.move(x+box[2]*w,y+box[3]*h)
            page.mouse.down()
            page.mouse.move(x+box[0]*w,y+box[1]*h,steps=6)
            page.mouse.up()
            canvas.locator('.ivr-region').wait_for()
        if phase=='edit':
            prior = canvas.locator('.ivr-region').bounding_box()
            view = img.bounding_box()
            assert abs(prior['x']-view['x']-BOX[0]*view['width'])<2
            button('4×',dialog).click()
            zoomed = img.bounding_box()
            area = dialog.locator('.ivr-viewport').bounding_box()
            assert abs(zoomed['width']-4*view['width'])<2
            assert area['x']>=0 and area['x']+area['width']<=807 and 0<=area['y']<636-area['height']
            enlarged = canvas.locator('.ivr-region').bounding_box()
            assert abs((enlarged['x']-zoomed['x'])/zoomed['width']-BOX[0])<.002
            x,y = area['x']+area['width']/2,area['y']+area['height']/2
            assert enlarged['x']<x<enlarged['x']+enlarged['width']
            page.mouse.move(x,y)
            page.mouse.down()
            page.mouse.move(x+53,y+31,steps=5)
            page.mouse.up()
            assert abs(img.bounding_box()['x']-zoomed['x']-53)<2
            button('复原',dialog).click()
            assert img.bounding_box()==view
            button('修改位置',dialog).click()
            draw([.1,.1,.5,.6])
            button('取消',dialog).click()
            assert canvas.locator('.ivr-region').bounding_box()==prior
            button('修改位置',dialog).click()
        else:
            button('标记烟羽',dialog).click()
        draw([.1,.1,.4,.3])
        button('重画',dialog).click()
        assert not button('保存为有烟',dialog).is_enabled()
        if phase=='edit':
            button('4×',dialog).click()
            button('平移画面',dialog).click()
            page.mouse.move(x,y)
            page.mouse.down()
            page.mouse.move(x-90,y,steps=4)
            page.mouse.up()
            button('框选烟羽',dialog).click()
        draw(BOX if phase=='mark' else [BOX[0]-.008,BOX[1]-.005,BOX[2],BOX[3]])
        if phase=='edit':
            button('2×',dialog).click()
            button('4×',dialog).click()
            assert dialog.evaluate("d => d.scrollWidth<=d.clientWidth && d.scrollHeight<=d.clientHeight+1")
        dialog.screenshot(path=destination)
        with page.expect_response(lambda r: '/review' in r.url and r.request.method=='POST') as result:
            button('保存为有烟',dialog).click()
        assert result.value.ok
        page.locator('.ivr-review [role=status]').first.wait_for()
        assert not errors
        browser.close()


if __name__=='__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.models import now
    from tests.test_industry_video import _station,worker,engine
    from tests.test_fire_sampling import _sample,_read,_endpoint

    @pytest.mark.skipif(not os.getenv('GA_FIRE_PYRO_FRAMES'),reason='Needs the frozen French JPEG archive')
    def test_replay_and_correct_frame(client,account,monkeypatch,tmp_path):
        photo = (Path(os.environ['GA_FIRE_PYRO_FRAMES'])/PHOTO).read_bytes()
        assert sha256(photo).hexdigest()==DIGEST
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
            host = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(),'allowed_origins',host)
            for wid,url,current,_,_ in _station(client,account):
                path = _endpoint(url,current)
                _sample(client,path)
                monkeypatch.setattr(worker,'capture',lambda *args: [(now(),photo)])
                assert worker.watch_once(wid)
                assert _read(client,path)['spot']==1 and not current()['latest']['alarm']
                for phase in ('mark','edit'):
                    payload = [host,wid,url.split('/')[-1],account[0],account[1],phase,str(tmp_path/(phase+'.png'))]
                    subprocess.run([python,__file__],input=json.dumps(payload),
                                   text=True,check=True,timeout=75)
                    engine().dispose()
                    row, = _read(client,path,'missed')['frames']
                    assert row['label']=='smoke' and row['region'][0]==pytest.approx(
                        BOX[0]-(.008 if phase=='edit' else 0),abs=.002)
                    assert row['region'][2:]==pytest.approx(BOX[2:],abs=.002)
                    assert client.get(path+'/spot/'+row['id']).content==photo
        finally:
            server.should_exit=True
            thread.join(5)
