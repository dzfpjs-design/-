"""Browser process for the isolated PostgreSQL fire workflow."""
import json
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run():
    url, username, password, folder, digests, *measurements = json.load(sys.stdin)
    with sync_playwright() as runner:
        browser = runner.chromium.launch()
        page = browser.new_page(viewport={'width': 807, 'height': 636}, locale='zh-CN', timezone_id='Asia/Shanghai')
        errors = []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.set_default_timeout(8000)
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        rows = page.locator('button.ia-row').filter(has_text='紧急')
        pair = page.get_by_role('region', name='无人机回传')

        def open_incident(target=pair):
            rows.first.or_(target).first.wait_for()
            if not target.is_visible():
                rows.first.click()
            expect(target).to_be_visible()

        if digests is None:
            result = page.locator('.ia-fusion')
            for width, height in ((807, 636), (390, 844)):
                page.set_viewport_size(dict(width=width, height=height))
                if width == 390:
                    page.reload()
                open_incident(result)
                expect(result).to_contain_text('现场反馈与异常线索不一致')
                expect(result).to_contain_text('无人机飞行中曾报告异常，降落时回报未见异常')
                expect(result).not_to_contain_text('仍需地面核实')
                assert result.evaluate("el => el.classList.contains('is-conflict')")
                expect(result).not_to_contain_text('异常来源　无人机')
                expect(pair).to_have_count(0)
                expect(page.get_by_role('button', name='派人复查')).to_be_visible()
                expect(page.get_by_role('button', name='排除并归档')).to_have_count(0)
                result.get_by_role('group', name='按来源核对').get_by_role('button', name='无人机').click()
                detail = result.get_by_role('region', name='无人机依据')
                expect(detail).to_contain_text('飞行中回报异常')
                expect(detail).to_contain_text('降落回报 · 未见异常')
                expect(detail.locator('time')).to_have_count(2)
                times = detail.locator('time').evaluate_all('list => list.map(t => Date.parse(t.dateTime))')
                assert times[0] < times[1]
                assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
                assert result.evaluate("el => el.scrollWidth <= el.clientWidth+1")
                result.screenshot(path=str(Path(folder)/f'conflict-{width}.png'))
            assert not errors
            browser.close()
            return

        page.route('**/flight-images/*/thermal', lambda route: route.fulfill(status=503), times=1)
        open_incident()
        expect(pair.get_by_role('button', name='放大查看可见光')).to_be_visible()
        expect(pair.get_by_role('button', name='重试查看')).to_be_visible()
        expect(pair).not_to_contain_text('°C')
        pair.get_by_role('button', name='重试查看').click()
        for width, height in ((807, 636), (390, 844), (1280, 800)):
            page.set_viewport_size(dict(width=width, height=height))
            if width == 390:
                page.reload()
                open_incident()
            if measurements:
                expect(pair).to_contain_text(measurements[0])
            else:
                expect(pair).not_to_contain_text('°C')
            for name, digest in zip(('可见光', '热红外'), digests):
                preview = pair.get_by_role('button', name='放大查看' + name)
                expect(preview).to_be_visible()
                image = preview.locator('img')
                assert image.evaluate("""async (img, size) => {
                    await img.decode();
                    if (img.naturalWidth !== size[0] || img.naturalHeight !== size[1]) return 'unexpected size';
                    const bytes = await (await fetch(img.src)).arrayBuffer();
                    const sha = await crypto.subtle.digest("SHA-256",bytes);
                    return Array.from(new Uint8Array(sha),x=>x.toString(16).padStart(2,"0")).join("");
                }""", [640,512] if measurements else [254,254]) == digest
                preview.click()
                modal = pair.get_by_role('dialog', name=name+'大图')
                expect(modal.locator('img')).to_be_visible()
                modal.get_by_role('button', name='关闭大图').click()
                expect(modal).not_to_be_visible()
            assert pair.evaluate("el => el.scrollWidth <= el.clientWidth+1")
            assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
            pair.screenshot(path=str(Path(folder)/f'flight-{width}.png'))
            if width == 807:
                page.route('**/flight-images/*/thermal', lambda route: route.fulfill(status=503), times=1)
            times = pair.locator(':scope > figure time').evaluate_all('list => list.map(t => t.dateTime)')
            pair.get_by_role('button', name='同屏对照', exact=True).click()
            dialog = page.get_by_role('dialog', name='无人机同屏对照')
            expect(dialog).to_be_visible()
            expect(dialog.get_by_role('button', name='对照定位')).to_have_count(0)
            panes = dialog.locator('figure')
            first, second = panes.nth(0), panes.nth(1)
            zoom = first.locator('.iv-focus')
            first.get_by_role('button', name='放大画面').click()
            expect(zoom).to_have_attribute('data-scale', '2')
            if width == 807:
                expect(second.get_by_role('button', name='重试查看')).to_be_visible()
                expect(dialog).not_to_contain_text('°C')
                second.get_by_role('button', name='重试查看').click()
            expect(second.locator('.iv-focus')).to_have_attribute('data-scale', '1')
            if measurements:
                expect(dialog).to_contain_text(measurements[0])
            else:
                expect(dialog).not_to_contain_text('°C')
            expect(zoom).to_have_attribute('data-scale', '2')
            for index, digest in enumerate(digests):
                pane = panes.nth(index)
                expect(pane.locator('time')).to_have_attribute('datetime', times[index])
                assert pane.locator('img').evaluate("""async img => {
                    await img.decode();
                    const bytes = await (await fetch(img.src)).arrayBuffer();
                    const sha = await crypto.subtle.digest('SHA-256', bytes);
                    return Array.from(new Uint8Array(sha),x=>x.toString(16).padStart(2,'0')).join('');
                }""") == digest
                expect(pane.locator('.iv-focus')).to_be_in_viewport(ratio=0.99)
            rect = zoom.bounding_box()
            if width>700:
                other = second.locator('.iv-focus').bounding_box()
                assert abs(rect['y']+rect['height']/2-other['y']-other['height']/2)<1
            assert rect['width'] > 160 and rect['height'] > 160
            x, y = rect['x'] + rect['width']/2, rect['y'] + rect['height']/2
            before = zoom.locator('img').evaluate('img => img.style.transform')
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + 32, y + 12, steps=4)
            page.mouse.up()
            page.wait_for_function('prev => document.querySelector(".ia-flight-frame img").style.transform !== prev', arg=before)
            first.get_by_role('button', name='恢复全图').click()
            expect(zoom).to_have_attribute('data-scale', '1')
            assert dialog.evaluate("el => el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1")
            page.screenshot(path=str(Path(folder)/f'flight-compare-{width}.png'))
            if width == 390:
                page.keyboard.press('Escape')
            else:
                dialog.get_by_role('button', name='关闭对照').click()
            expect(dialog).not_to_be_visible()
            expect(page.locator('dialog.ia-flight-compare img')).to_have_count(0)
            expect(pair.get_by_role('button', name='放大查看可见光')).to_be_visible()
        if measurements:
            page.route('**/flight-images/*/thermal', lambda route: route.fulfill(status=403), times=1)
            pair.get_by_role('button', name='同屏对照', exact=True).click()
            expect(page.get_by_text('无人机画面访问权限已变更，请刷新材料。')).to_be_visible()
            expect(page.locator('.ia-flight-pair img')).to_have_count(0)
        assert not errors
        browser.close()


if __name__ == '__main__':
    run()
