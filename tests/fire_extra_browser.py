"""Verify the read-only report against actual local images without serving an app."""
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright


def visible(page):
    page.wait_for_function("""()=>{
        const pic=document.querySelector('#whole');
        const crops=[...document.querySelectorAll('.crop:not(:disabled) img')];
        return pic.complete && pic.naturalWidth>0 && pic.clientWidth>0 &&
               crops.every(p=>p.complete && !p.hidden && p.naturalWidth>0) &&
               crops.some(p=>p.src===pic.src);
    }""", timeout=4000)


def check(path, shots):
    with sync_playwright() as tools:
        browser = tools.chromium.launch()
        page = browser.new_page()
        errors, remote = [], []
        page.on("pageerror", lambda err: errors.append(err.message))
        page.on("request", lambda req: remote.append(req.url) if not req.url.startswith('file:') else None)
        page.goto(path.as_uri())
        visible(page)
        assert page.locator('#views option').count() == 46
        assert page.locator('#time').inner_text() == '+59 秒'
        assert '小范围' in page.locator('#alert').inner_text()
        for w, h in [(1280, 800), (807, 636), (390, 844)]:
            page.set_viewport_size(dict(width=w, height=h))
            page.wait_for_timeout(80)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert page.evaluate('document.documentElement.scrollHeight <= innerHeight'), w
            assert page.locator('#marker').bounding_box()['width'] > 40
            if shots:
                page.screenshot(path=shots/f'{w}.png')
        page.set_viewport_size(dict(width=1100, height=760))
        assert '61 秒后报警' in page.locator('#later').inner_text()
        left = page.locator('#marker').evaluate('node=>node.style.left')
        page.locator('#later').click()
        visible(page)
        assert page.locator('#time').inner_text() == '+120 秒'
        assert '主模型报警' in page.locator('#alert').inner_text()
        assert left == page.locator('#marker').evaluate('node=>node.style.left')
        page.keyboard.press('ArrowLeft')
        visible(page)
        assert page.locator('#time').inner_text() == '+59 秒'
        page.get_by_role('button', name='持续报警', exact=True).click()
        visible(page)
        assert '起点前' in page.locator('#alert').inner_text()
        page.locator('#first').click()
        visible(page)
        assert page.locator('#time').inner_text().startswith('-')
        page.locator('#zero').click()
        visible(page)
        x = page.locator('#marker').bounding_box()['x']
        page.locator('.heads button').nth(1).click()
        assert page.locator('#marker').bounding_box()['x'] > x+100
        page.locator('#scene').click(position=dict(x=10, y=20))
        assert page.locator('#marker').bounding_box()['x'] < x
        page.locator('.crop').last.click()
        visible(page)
        stamp = page.locator('#time').inner_text()
        page.reload()
        visible(page)
        assert page.locator('#time').inner_text() == stamp and 'Bunnie' in page.locator('#views option:checked').inner_text()
        page.get_by_role('button', name='延迟报警').click()
        visible(page)
        assert page.locator('#time').inner_text() == '+480 秒'
        hints = set()
        for _ in range(4):
            page.locator('#nextHint').click()
            visible(page)
            hints.add(page.url)
            assert '小范围' in page.locator('#alert').inner_text()
        assert len(hints) == 4
        controls = set()
        for _ in range(4):
            page.locator('#work').click()
            visible(page)
            controls.add(page.url)
            assert '值守对照' in page.locator('#origin').inner_text()
            assert page.locator('#time').inner_text() == '0 秒'
            assert '小范围' in page.locator('#alert').inner_text()
        assert len(controls) == 4 and controls.isdisjoint(hints)
        for i in range(42):
            page.locator('#views').select_option(str(i))
            visible(page)
        page.locator('#step').focus()
        page.keyboard.press('Home')
        visible(page)
        assert page.locator('#prev').is_disabled()
        page.keyboard.press('End')
        visible(page)
        assert page.locator('#next').is_disabled()
        page.locator('#whole').evaluate("node=>node.src='./unavailable-frame.jpg'")
        page.locator('#failure').wait_for(state='visible', timeout=2500)
        page.locator('#prev').click()
        visible(page)
        assert page.locator('#failure').is_hidden()
        assert not errors and not remote, (errors, len(remote))
        browser.close()
        print('42 streams, 4 suggestions, 4 background cases, 3 layouts, offline navigation passed')


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
