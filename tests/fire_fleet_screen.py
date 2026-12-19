"""Drive built UI in a separate Chromium environment against the isolated workspace."""
import json
from pathlib import Path
import re
import sys

from playwright.sync_api import expect, sync_playwright


def run():
    desk, login, secret, folder = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width': 1280, 'height': 850}, locale='zh-CN')
        page.set_default_timeout(18000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        page.goto(desk)
        page.locator('input[autocomplete=username]').fill(login)
        page.locator('input[type=password]').fill(secret)
        page.locator('form button').first.click()

        def click(name, root=page):
            root.get_by_role('button', name=name, exact=True).click()

        def enter():
            click("智能体管理")
            click("视频值守")
            expect(cards).to_have_count(12, timeout=18000)

        def shot(name):
            bar.scroll_into_view_if_needed()
            assert bar.evaluate('x=>x.scrollWidth<=x.clientWidth+1')
            assert cards.first.evaluate('x=>x.scrollWidth<=x.clientWidth+1')
            page.screenshot(path=str(Path(folder) / (name+'.png')))

        cards = page.locator('.iv-camera')
        bar = page.locator('.iv-fleet')
        search = page.get_by_label('查找机位')
        enter()
        expect(bar).to_contain_text('295 路 · 第 1 / 25 页')
        click('下一页')
        expect(bar).to_contain_text('第 2 / 25 页')
        selector = page.get_by_label('定位需关注机位')
        frozen = selector.locator('option',has_text='林道293')
        selector.select_option(value=frozen.get_attribute('value'))
        expect(page.locator('.iv-camera:focus')).to_contain_text('疑似冻结')
        expect(page.locator('.iv-camera:focus .iv-ok')).to_have_count(0)
        suspect = selector.locator('option',has_text='林道294')
        selector.select_option(value=suspect.get_attribute('value'))
        expect(page.locator('.iv-camera:focus')).to_contain_text('等候重试')
        search.fill('林道295')
        expect(cards).to_have_count(1)
        expect(cards).to_contain_text('巡护点295')
        shot('fleet')
        pattern = re.compile(r'/video-watch\?compact=true')
        def lose(route):
            route.abort()
        page.route(pattern, lose)
        click('刷新状态')
        expect(cards).to_contain_text('状态待更新')
        expect(cards.locator('.iv-ok')).to_have_count(0)
        expect(cards.get_by_role('button', name='立即复查')).to_be_disabled()
        page.set_viewport_size({'width':390, 'height':844})
        shot('retry')
        page.unroute(pattern, lose)
        expect(cards.locator('.iv-ok')).to_have_count(1, timeout=18000)
        expect(search).to_have_value('林道295')
        click('停止值守', cards)
        click('确认停止', cards)
        stopped = page.locator('.iv-camera:focus')
        expect(stopped).to_contain_text('巡护点295', timeout=18000)
        selected = cards.filter(has_text='巡护点295')
        expect(selected.locator('.iv-setup select option')).to_have_count(2)
        selected.scroll_into_view_if_needed()
        expect(selected.locator('select')).to_be_in_viewport()
        page.screenshot(path=str(Path(folder) / 'rebind.png'))
        click('开启值守', selected)
        click('确认开启', selected)
        expect(selected.get_by_role('button', name='停止值守')).to_be_visible(timeout=18000)
        page.reload()
        enter()
        search.fill('林道295')
        expect(cards).to_have_count(1)
        expect(cards.locator('.iv-ok')).to_have_count(1)
        page.route(pattern, lambda r:r.fulfill(status=403,json={'detail':'授权已变化'}))
        click('刷新状态')
        expect(cards).to_have_count(0)
        expect(bar).to_have_count(0)
        expect(page.locator('.iv-watch')).to_contain_text('值守权限或机位已变化')
        assert not errors
        browser.close()


if __name__=='__main__':
    run()
