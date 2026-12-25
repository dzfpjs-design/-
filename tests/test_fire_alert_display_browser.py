"""Exercise the deployed duty-page bundle against the disposable test database."""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def _browser():
    from playwright.sync_api import expect, sync_playwright
    url, username, password, burst = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        size = dict(width=390,height=680) if burst else dict(width=1280,height=840)
        page = browser.new_page(viewport=size, locale='zh-CN')
        errors, attempts = [], []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))

        if burst < 0:
            page.goto(url)
            page.locator('input[autocomplete=username]').fill(username)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            ready = Path(os.environ['GA_FIRE_DUTY_READY'])
            draft = '北坡巡查，请核对林道入口'
            if burst == -1:
                page.get_by_role('button', name='发起任务', exact=True).click(timeout=7000)
                page.locator('.ia-new textarea').fill(draft)
                rows = page.locator('.ia-arrival article')
                titles = rows.locator('p')
                defer = '稍后'
            else:
                page.get_by_role('button', name='态势地图', exact=True).click(timeout=7000)
                page.get_by_role('button', name='全屏态势地图', exact=True).click(timeout=7000)
                rows = page.locator('.fx-large .ia-scene-row')
                titles = rows.locator('span')
                defer = '收起提醒'
            displayed = set()

            def receipt(response):
                if response.ok and response.url.endswith('/alerts/shown'):
                    displayed.add(response.request.post_data_json['task_id'])

            page.on('response', receipt)
            ready.touch()
            expect(rows).to_have_count(3, timeout=14000)
            for i in range(3):
                expect(titles.nth(i)).to_be_in_viewport()
            if burst == -2:
                expect(page.locator('.fx-large select[aria-label="当前事件"] option')).to_have_count(3)
                assert len(set(titles.all_inner_texts())) == 3
            if out := os.getenv('GA_FIRE_DUTY_SCREENS'):
                page.screenshot(path=Path(out)/('draft.png' if burst == -1 else 'map.png'))
            count = 5 if burst == -1 else 3
            limit = time.monotonic()+22
            while len(displayed) < count and time.monotonic() < limit:
                page.wait_for_timeout(150)
            assert len(displayed) == count and not errors
            rows.first.get_by_role('button', name=defer).click()
            with page.expect_response(lambda r:r.url.endswith('/alerts') and r.ok, timeout=7000):
                pass
            expect(rows).to_have_count(min(3, count-1))
            if burst == -1:
                expect(page.locator('.ia-arrival')).to_contain_text('另有 1 条提醒')
                expect(page.locator('.ia-new textarea')).to_have_value(draft)
            else:
                expect(page.locator('.fx-large')).to_be_visible()
            browser.close()
            return

        if burst:
            page.goto(url)
            page.locator('input[autocomplete=username]').fill(username)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            titles = page.locator('.ia-inbox .ia-alert-item b')
            expect(titles).to_have_count(burst)
            expect(titles.nth(1)).to_be_in_viewport()
            expect(titles.last).not_to_be_in_viewport()
            hint = page.locator('.ia-inbox .ia-alert-item small').filter(has_text='同机位画面相隔')
            expect(hint).to_have_count(1)
            expect(hint).to_contain_text('3 分')
            assert hint.evaluate('el=>el.scrollWidth<=el.clientWidth')
            if out:=os.getenv('GA_FIRE_BURST_SCREENSHOT'):
                page.screenshot(path=out)
            # Keep the page untouched. Unseen titles should pass through
            # the second position, without consuming a single assignment.
            end = time.monotonic()+25
            while True:
                with page.expect_response(lambda r:r.url.endswith('/alerts') and r.ok,timeout=6500) as poll:
                    pass
                items = poll.value.json()['items']
                assert len(items)==burst and not errors
                if all('display_token' not in item for item in items):
                    break
                assert time.monotonic()<end
            expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 '+str(burst))
            browser.close()
            return

        def transient(route):
            attempts.append(route.request.post_data_json['task_id'])
            if len(attempts) == 1:
                return route.fulfill(status=503, json={})
            route.continue_()

        page.route('**/alerts/shown', transient)
        page.goto(url)
        page.evaluate("Object.defineProperty(document,'visibilityState',{value:'hidden',configurable:true})")
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        title = page.locator('.ia-alert-item b')
        expect(title).to_be_in_viewport()
        page.wait_for_timeout(250)
        assert not attempts

        offscreen = page.add_style_tag(content='.ia-inbox .ia-alert-item{transform:translateY(2000px)}')
        expect(title).not_to_be_in_viewport()
        page.evaluate("delete document.visibilityState;document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(350)
        assert not attempts
        overlay = page.add_style_tag(content='body::after{content:"";position:fixed;inset:0;z-index:99999;background:white}')
        offscreen.evaluate('e=>e.remove()')
        expect(title).to_be_in_viewport()
        page.wait_for_timeout(350)
        assert not attempts

        def success(response):
            return response.url.endswith('/alerts/shown') and response.ok

        with page.expect_response(success,timeout=16000):
            overlay.evaluate('e=>e.remove()')
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        with page.expect_response(lambda r:r.url.endswith('/alerts') and r.ok) as poll:
            page.reload()
        assert 'display_token' not in poll.value.json()['recent']
        expect(title).to_be_in_viewport()
        expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 1')
        assert not errors and len(attempts) == 2
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.industry_alert_display import shown_at
    from generic_agents.industry_task_models import IndustryTask
    from tests.test_fire_continuity import alarms,stream
    from tests.test_industry_video import engine, process, station, worker

    def _serve(account,station,monkeypatch,burst=0,on_ready=None):
        wid,url = station[:2]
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
            site = 'http://127.0.0.1:' + str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            target = f'{site}/setup/?view=industry&instance={url.split("/")[-1]}&workspace={wid}'
            def run_browser():
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], check=True,
                               text=True, timeout=45, input=json.dumps([target,*account[:2],burst]))

            if on_ready is None:
                run_browser()
            else:
                ready = Path(os.environ['GA_FIRE_DUTY_READY'])
                with ThreadPoolExecutor(max_workers=1) as executor:
                    proc = executor.submit(run_browser)
                    deadline = time.monotonic()+19
                    while not ready.exists() and not proc.done() and time.monotonic()<deadline:
                        time.sleep(.05)
                    if ready.exists():
                        on_ready()
                    proc.result()
                    assert ready.exists()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
        engine().dispose()


    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires a built dashboard and Chromium')
    @pytest.mark.parametrize('mode', [-1, -2], ids=['draft','fullscreen'])
    def test_busy_mobile_duty_display(account, station, stream, monkeypatch, tmp_path, mode):
        wid, observe = stream
        monkeypatch.setenv('GA_FIRE_DUTY_READY', str(tmp_path/'ready'))

        count = 5 if mode == -1 else 3

        def send_alarms():
            for i in range(count):
                assert observe(190*i, box=(.67,.2,.82,.38) if i%2 else (.1,.2,.3,.4))

        _serve(account, station, monkeypatch, mode, send_alarms)
        mapping = alarms(wid)
        assert len(set(mapping.values())) == count
        with Session(engine()) as db:
            for signal, task in mapping.items():
                assert shown_at(db, wid, task, signal)
                item = db.get(IndustryTask, task)
                assert item.status == 'pending' and item.accepted_at is None

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires a built dashboard and Chromium')
    def test_mobile_burst_shows_all_titles_without_accepting(account,station,stream,monkeypatch):
        wid,observe = stream
        for i in range(5):
            assert observe(190*i,box=(.67,.2,.82,.38) if i%2 else (.1,.2,.3,.4))
        mapping = alarms(wid)
        assert len(set(mapping.values()))==5
        _serve(account,station,monkeypatch,5)
        with Session(engine()) as db:
            for signal,task in mapping.items():
                assert shown_at(db,wid,task,signal)
                assert db.get(IndustryTask,task).status=='pending'


    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires a built dashboard and Chromium')
    def test_title_visibility_retry_and_restart(account, station, monkeypatch):
        wid, url, current, _, _ = station
        assert worker.watch_once(wid)
        signal = current()['frame']['signal']
        process(wid)
        _serve(account,station,monkeypatch)
        with Session(engine()) as db:
            task, = db.scalars(select(IndustryTask).filter_by(workspace_id=wid))
            assert shown_at(db,wid,task.id,signal)
            assert task.status == 'pending' and task.accepted_at is None
