"""Browser process for the isolated PostgreSQL fire workflow."""
import json
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run():
    url, username, password, folder, digests = json.load(sys.stdin)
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
                assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
                assert result.evaluate("el => el.scrollWidth <= el.clientWidth+1")
                result.screenshot(path=str(Path(folder)/f'conflict-{width}.png'))
            assert not errors
            browser.close()
            return

        page.route('**/flight-images/*/thermal', lambda route: route.fulfill(status=503), times=1)
        open_incident()
        expect(pair.get_by_role('button', name='放大查看可见光')).to_be_visible()
        pair.get_by_role('button', name='重试查看').click()
        for width, height in ((807, 636), (390, 844)):
            page.set_viewport_size(dict(width=width, height=height))
            if width == 390:
                page.reload()
                open_incident()
            for name, digest in zip(('可见光', '热红外'), digests):
                preview = pair.get_by_role('button', name='放大查看' + name)
                expect(preview).to_be_visible()
                image = preview.locator('img')
                assert image.evaluate("""async img => {
                    await img.decode();
                    if (img.naturalWidth !== 254 || img.naturalHeight !== 254) return 'unexpected size';
                    const bytes = await (await fetch(img.src)).arrayBuffer();
                    const sha = await crypto.subtle.digest("SHA-256",bytes);
                    return Array.from(new Uint8Array(sha),x=>x.toString(16).padStart(2,"0")).join("");
                }""") == digest
                preview.click()
                modal = pair.get_by_role('dialog', name=name+'大图')
                expect(modal.locator('img')).to_be_visible()
                modal.get_by_role('button', name='关闭大图').click()
                expect(modal).not_to_be_visible()
            assert pair.evaluate("el => el.scrollWidth <= el.clientWidth+1")
            assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
            pair.screenshot(path=str(Path(folder)/f'flight-{width}.png'))
        assert not errors
        browser.close()


if __name__ == '__main__':
    run()
