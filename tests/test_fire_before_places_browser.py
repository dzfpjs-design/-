"""Two local judgments on one earlier photo, using a controlled camera and disposable DB."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time


def _browser():
    from playwright.sync_api import expect, sync_playwright

    target, user, password = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=807, height=636), locale='zh-CN')
        page.set_default_timeout(9500)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)[:90]))
        page.goto(target)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts/shown') and r.ok):
            page.locator('form button').first.click()
        page.locator('section.ia-inbox button.ia-alert-item').filter(has_text='疑似烟雾').first.click()
        compare = page.get_by_role('button', name='对比报警前画面', exact=True).first
        dialog = page.get_by_role('dialog', name='对比报警前画面')
        places = dialog.get_by_role('group', name='定位报警处')
        notes = dialog.get_by_role('group', name='报警前画面初判')
        whole, first, second = (places.get_by_role('button', name=n, exact=True)
                                for n in ('整张画面', '报警位置 1', '另一处疑点'))
        landmark, smoke = (notes.get_by_role('button', name=n, exact=True)
                           for n in ('固定地物', '疑似烟雾'))

        def check(place, selected=None):
            expect(place).to_have_attribute('aria-pressed', 'true')
            expect(places.locator('[aria-pressed=true]')).to_have_count(1)
            expect(notes.locator('[aria-pressed=true]')).to_have_count(int(selected is not None))
            if selected is not None:
                expect(selected).to_have_attribute('aria-pressed', 'true')
            expect(dialog.locator('.ifo-box')).to_have_count(0 if place is whole else 2)

        compare.click()
        expect(landmark).to_be_enabled()
        check(whole)
        first.click()
        # The write never reached the service. Querying current state must not
        # save the draft, claim success or lose its original retry identity.
        attempts = []
        def drop_write(route):
            attempts.append(route.request.post_data_json)
            route.abort()
        page.route('**/before-notes', drop_write, times=1)
        landmark.click()
        expect(dialog.get_by_role('alert')).to_contain_text('保存结果待确认')
        dialog.get_by_role('button', name='查看已存记录').click()
        expect(dialog.get_by_role('alert')).to_contain_text('暂无已存初判')
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/before-notes')) as resend:
            dialog.get_by_role('button', name='重试保存').click()
        assert attempts == [resend.value.request.post_data_json] and resend.value.json()['version'] == 1
        check(first, landmark)
        second.click()
        check(second)

        def lose_receipt(route):
            assert route.request.method == 'POST'
            reply = route.fetch()
            assert reply.ok and reply.json()['version'] == 2
            route.abort()

        page.route('**/before-notes', lose_receipt, times=1)
        smoke.click()
        expect(dialog.get_by_role('alert')).to_contain_text('保存结果待确认')
        expect(first).to_be_disabled()
        with page.expect_response(lambda r: r.request.method == 'GET' and r.url.endswith('/before-notes') and r.ok):
            dialog.get_by_role('button', name='查看已存记录').click()
        check(second, smoke)
        whole.click()
        check(whole)
        dialog.get_by_role('button', name='关闭', exact=True).click()
        expect(dialog).to_have_count(0)
        page.reload()
        compare.click()
        expect(first).to_contain_text('固定地物')
        expect(second).to_contain_text('疑似烟雾')
        check(whole)
        for width, height in ((807, 636), (360, 640)):
            page.set_viewport_size(dict(width=width, height=height))
            first.click()
            check(first, landmark)
            second.click()
            check(second, smoke)
            assert dialog.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1')
            for control in (whole, first, second, landmark, smoke):
                expect(control).to_be_in_viewport(ratio=.99)
            if folder := os.getenv('GA_FIRE_ONSET_SCREENSHOTS'):
                page.screenshot(path=str(Path(folder) / f'before-places-{width}.png'))
        assert not errors
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from tests.test_fire_alarm_areas import MARKS, reading
    from tests.test_fire_alarm_window import _replay
    from tests.test_fire_before_alarm import _enable, station
    from tests.test_industry_video import engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires a built dashboard and Chromium')
    def test_two_places_in_one_duty_photo(client, account, station, monkeypatch):
        wid, url, current, _, _ = station
        _enable(client, station)
        _replay(monkeypatch)
        infer = worker.infer

        def detect(batch, *args):
            rows = infer(batch, *args)
            rows[-1] = reading(view_stable=True)
            return rows

        monkeypatch.setattr(worker, 'infer', detect)
        assert worker.watch_once(wid)
        process(wid)
        task, = _ok(client.get(url + '/tasks'))['items']
        endpoint = f"{url}/tasks/{task['id']}/frames/{current()['frame']['signal']}/before-notes"
        engine().dispose()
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
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps([target, *account[:2]]),
                           text=True, timeout=55, check=True)
        finally:
            server.should_exit = True
            thread.join(5)
            engine().dispose()

        saved = _ok(current.staff.get(endpoint))
        assert saved['version'] == 2 and [p['region'] for p in saved['places']] == MARKS
        assert all(frame['note'] is None for frame in saved['frames'])
        assert saved['frames'][-1]['marks'] == [dict(note='landmark', by='other'), dict(note='smoke', by='other')]
        assert all(m['note'] is None for frame in saved['frames'][:-1] for m in frame['marks'])
