"""Exercise paired point selection in the actual workbench on an isolated server."""
import json
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright


def run():
    url, username, password, folder, expected = json.load(sys.stdin)
    with sync_playwright() as runner:
        browser = runner.chromium.launch()
        page = browser.new_page(locale='zh-CN', timezone_id='Asia/Shanghai')
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        page.set_default_timeout(7000)
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        pair = page.get_by_role('region', name='无人机回传')
        dialog = page.get_by_role('dialog', name='无人机同屏对照')
        switch = dialog.get_by_role('button', name='对照定位')
        frames = dialog.locator('.iv-focus')
        selected = dialog.locator('.ia-flight-point[data-kind=picked]')
        estimate = dialog.locator('.ia-flight-point[data-kind=estimated]')
        out = dialog.get_by_text('超出另一画面范围')

        def point(index, x, y):
            bounds = frames.nth(index).bounding_box()
            page.mouse.click(bounds['x']+bounds['width']*x, bounds['y']+bounds['height']*y)

        def verify(index):
            expect(selected).to_be_visible()
            expect(estimate).to_be_visible()
            def pos(marker):
                return marker.evaluate('e=>[parseFloat(e.style.left)/100,parseFloat(e.style.top)/100]')
            x,y = pos(selected)
            u,v = pos(estimate)
            a,b,c,d,e,f = expected['reverse' if index else 'forward']
            assert abs(a*x+b*y+c-u)<.001 and abs(d*x+e*y+f-v)<.001

        for width,height in ((1280,840),(807,636),(390,844)):
            page.set_viewport_size(dict(width=width,height=height))
            if width != 1280:
                page.reload()
            rows = page.locator('button.ia-row').filter(has_text='紧急')
            rows.first.or_(pair).first.wait_for()
            if not pair.is_visible():
                rows.first.click()
            expect(pair).to_be_visible()
            expect(pair).not_to_contain_text('°C')
            button = pair.get_by_role('button', name='同屏对照',exact=True)
            if width == 1280:
                expect(pair.locator('img:visible')).to_have_count(2)
                page.route('**/flight-images/*/thermal', lambda r: r.fulfill(status=503), times=1)
            button.click()
            if width == 1280:
                retry = dialog.get_by_role('button', name='重试查看')
                expect(retry).to_be_visible()
                expect(switch).to_have_count(0)
                retry.click()
            expect(switch).to_have_attribute('aria-pressed','false')
            switch.click()
            expect(frames).to_have_count(2)
            expect(switch).to_have_attribute('aria-pressed','true')
            expect(frames.first).to_have_attribute('data-locating','true')
            expect(frames.first).to_be_in_viewport(ratio=.99)
            point(0,761.5/960,339.5/770)
            verify(0)
            assert dialog.evaluate("e => e.scrollWidth<=e.clientWidth+1 && e.scrollHeight<=e.clientHeight+1")
            page.screenshot(path=str(Path(folder)/f'point-{width}.png'))
            point(1,.01,.2)
            expect(out).to_be_visible()
            expect(estimate).to_have_count(0)
            assert dialog.evaluate("e => e.scrollWidth<=e.clientWidth+1 && e.scrollHeight<=e.clientHeight+1")
            point(1,726/960,316/770)
            verify(1)
            expect(out).to_have_count(0)
            frames.first.press('Enter')
            verify(0)
            frames.first.press('ArrowRight')
            verify(0)
            frames.first.press('+')
            expect(frames.first).to_have_attribute('data-scale','2')
            point(0,.4,.7)
            expect(estimate).to_be_visible()
            frames.first.press('Home')
            verify(0)
            switch.click()
            expect(estimate).to_have_count(0)
            expect(selected).to_have_count(0)
            page.keyboard.press('Escape')
            expect(dialog).not_to_be_visible()
            button.click()
            expect(switch).to_have_attribute('aria-pressed','false')
            expect(selected).to_have_count(0)
            dialog.get_by_role('button',name='关闭对照').click()
        page.route('**/flight-images/*/thermal',lambda r:r.fulfill(status=403),times=1)
        button.click()
        expect(page.get_by_text('无人机画面访问权限已变更，请刷新材料。')).to_be_visible()
        expect(page.locator('.ia-flight-pair img')).to_have_count(0)
        assert not errors
        browser.close()


if __name__ == '__main__':
    run()
