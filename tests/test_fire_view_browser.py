"""One assigned user signs for the new camera alert independently of the dispatch."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


def exercise():
    from playwright.sync_api import sync_playwright, expect
    url, user, password, directory = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1200, 390):
            page = browser.new_page(viewport=dict(width=width, height=820), locale='zh-CN',
                                    service_workers='block')
            page.set_default_timeout(7000)
            page.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc ==
                       urlsplit(url).netloc else r.abort())
            page.goto(url)
            page.locator('input[autocomplete=username]').fill(user)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            entry = page.locator('button.ia-row').filter(has_text='单独核查')
            expect(entry).to_have_count(1)
            entry.click()
            expect(page.get_by_text('已有事件的位置超出视野',exact=False).first).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=Path(directory)/f'case-{width}.png')
            if width == 1200:
                page.get_by_role('button',name='签收任务',exact=True).click()
            expect(page.locator('.ia-ack-done').first).to_be_visible()
            page.close()
        browser.close()


if __name__ == '__main__':
    exercise()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app as service
    from generic_agents.config import settings
    from tests.test_industry_camera_views import _dispatch, _ingest, _ok, place, VIEW, engine

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs Chromium and built workbench')
    def test_distinct_camera_intake_after_relogin(client, account, monkeypatch, tmp_path):
        _, api, camera, task = _dispatch(client,account,monkeypatch)
        place(client, task)
        _ok(client.put(api,json=dict(camera,version=1,camera_view={**VIEW,'heading':180})))
        _ingest(client,camera,{'smoke_probability':.98},age=0,scoped=True)
        base, origin = task.rsplit('/', 1)
        original = _ok(client.get(task))
        separate, = [v for v in _ok(client.get(base))['items'] if v['id']!=origin]
        app_id = base.split('/')[-2]
        server = uvicorn.Server(uvicorn.Config(service,host='127.0.0.1',port=0,log_level='warning',
                                               lifespan='off',access_log=False))
        thread = threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            host = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(),'allowed_origins',host)
            url = f"{host}/setup/?view=industry&instance={app_id}&workspace={account[2]}"
            payload = [url,account[0],account[1],str(tmp_path)]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(payload),
                           text=True,check=True,timeout=55)
        finally:
            server.should_exit=True
            thread.join(5)
        engine().dispose()
        assert _ok(client.get(task))['version']==original['version']
        assert _ok(client.get(base+'/'+separate['id']))['status']=='in_progress'
