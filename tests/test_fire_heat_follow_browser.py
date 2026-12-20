"""Check the duty desk after cloud cover interrupts a satellite heat observation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


def browser_case():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, state, times, output = json.load(sys.stdin)
    host = urlsplit(url).netloc
    destination = Path(output)
    destination.mkdir(parents=True, exist_ok=True)
    errors, writes = [], []

    def local_only(route):
        request = route.request
        target = urlsplit(request.url)
        if target.scheme != 'http' or target.netloc != host:
            route.abort()
            return
        if '/himawari/reviews' in target.path and request.method != 'GET':
            writes.append(request.method)
        route.continue_()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport=dict(width=1280, height=840), locale='zh-CN',
                                      service_workers='block')
        context.route('**/*', local_only)
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()

        hot = state == 'hot'
        outcome = '热异常再次出现' if hot else '本次未见热异常'
        region = page.get_by_role('region', name='卫星热异常')
        summary = region.locator('.ih-summary')
        follow = region.locator(f'.ih-follow[data-state="{state}"]')
        latest = follow.locator('.ih-latest')
        table = region.get_by_role('table', name='待复测观测' if hot else '上次热异常观测')
        for width in (1280, 390):
            page.set_viewport_size(dict(width=width, height=840))
            for attempt in range(2):
                if attempt or width == 390:
                    page.reload()
                expect(summary).to_contain_text('北区二号林班')
                expect(summary).to_contain_text('1 处' + outcome)
                expect(summary).to_have_attribute('aria-expanded', 'false')
                summary.click()
                expect(latest).to_contain_text(outcome)
                expect(latest.locator('time')).to_have_attribute('datetime', times[-1])
                expect(follow).to_contain_text('可能有云层遮挡')
                for stamp in times:
                    expect(follow.locator(f'time[datetime="{stamp}"]')).to_be_visible()
                expect(table.locator('tbody tr')).to_have_count(1)
                expect(table.locator('tbody td:not(:first-child)')).to_have_text(['370.0 K', '294.0 K', '76.0 K'])
                expect(region).not_to_contain_text('待复核')
                expect(region).not_to_contain_text('已排除')
                expect(region.locator('fieldset')).to_have_count(0)
                expect(region.get_by_role('button', name='保存意见')).to_have_count(0)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert follow.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
                if attempt:
                    region.screenshot(path=destination/f'follow-{state}-{width}.png')
                else:
                    summary.click()
                    expect(follow).not_to_be_visible()
        assert not errors and not writes
        browser.close()


if __name__ == '__main__':
    browser_case()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.db import engine
    from tests import test_fire_heat_follow as heat

    inbox = heat.inbox

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs Chromium and built workbench')
    @pytest.mark.parametrize('pattern', [('hot',), ('quiet', 'quiet')], ids=['hot', 'quiet'])
    def test_cloud_follow_up_survives_reload(client, inbox, account, monkeypatch, tmp_path, pattern):
        instance, _, _, _, _, endpoint, scan, read, _ = inbox
        # Use the same cloud mask and centre-pixel overrides as the acquisition tests.
        scans = [heat.acquire(monkeypatch, scan, i, state)
                 for i, state in enumerate(('hot', 'limited', *pattern))]
        assert scans[1]['quality'] == 'possibly_obscured'
        times = [row['observed_at'] for row in scans]
        result = heat.view(client, endpoint)
        item, = result['recent' if pattern[-1] == 'hot' else 'interrupted']
        assert [r['state'] for r in item['follow_up']['checks']] == list(pattern)
        assert read() == dict(items=[], pending=0)

        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                               lifespan='off', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = 'http://127.0.0.1:' + str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            url = f"{site}/setup/?view=industry&instance={instance['id']}&workspace={account[2]}"
            output = os.getenv('GA_HEAT_FOLLOW_OUTPUT') or str(tmp_path)
            payload = [url, account[0], account[1], pattern[-1], times, output]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps(payload),
                           text=True, check=True, timeout=90)
        finally:
            server.should_exit = True
            thread.join(5)
        assert not thread.is_alive()
        engine().dispose()
        assert heat.view(client, endpoint) == result
        assert read() == dict(items=[], pending=0)
