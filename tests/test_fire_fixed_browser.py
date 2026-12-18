"""Satellite caution is visible alongside its evidence and disappears after revocation."""
import json
import os
import subprocess
import sys
import threading
import time


def verify():
    from playwright.sync_api import sync_playwright
    url,username,password,available,path=json.load(sys.stdin)
    with sync_playwright() as p:
        b=p.chromium.launch(headless=True)
        page=b.new_page(viewport=dict(width=807,height=636),locale='zh-CN')
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_default_timeout(6500)
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        page.get_by_role('button',name='智能体管理').wait_for()
        page.reload()
        page.get_by_role('button',name='智能体管理').wait_for()
        page.locator('button.ia-row').filter(has_text='紧急').first.click()
        panel=page.locator('section.ia-incident-evidence')
        panel.locator('.ia-fusion').wait_for()
        panel.screenshot(path=path)
        fusion=panel.locator('.ia-fusion').inner_text()
        assert '请确认位置' not in fusion
        assert '烟雾传感器' in fusion and '卫星热异常' not in fusion
        assert ('固定热源' in fusion) is available
        assert panel.locator('.ia-report').filter(has_text='明显升温').count()==int(available)
        assert panel.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
        assert panel.locator('.ia-observations').evaluate("n=>n.scrollHeight<=n.clientHeight+1")
        assert not errors
        b.close()


if __name__=='__main__':
    verify()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from tests.test_fire_fixed_overlap import _exercise_overlap

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'),reason='Needs browser and built workbench')
    def test_alert_context_on_screen(client,account,monkeypatch,tmp_path):
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning',
                                             lifespan='off',access_log=False))
        thread=threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            host='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(),'allowed_origins',host)
            def inspect(instance,available):
                url=f'{host}/setup/?view=industry&instance={instance}&workspace={account[2]}'
                image=tmp_path/('conflict.png' if available else 'revoked.png')
                payload=[url,account[0],account[1],available,str(image)]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],text=True,
                               input=json.dumps(payload),check=True,timeout=45)
            _exercise_overlap(client,inspect)
        finally:
            server.should_exit=True
            thread.join(5)
