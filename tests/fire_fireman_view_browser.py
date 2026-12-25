"""Check the self-contained, private FireMan comparison on desktop and narrow screens."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright, expect


def verify(browser, root, width, height):
    page = browser.new_page(viewport={'width': width, 'height': height}, offline=True)
    page.set_default_timeout(5000)
    errors = []
    page.on('pageerror', lambda e: errors.append(type(e).__name__))
    page.on('request', lambda r: errors.append('external') if r.url.startswith('http') else None)
    page.goto((root/'无人机初烟逐帧对照.html').as_uri())
    at = page.locator
    jumps = at('#jumps button')

    def frame(key):
        expect(at('canvas')).to_have_attribute('data-frame', key)
        expect(at('#fail')).to_be_empty()
        assert page.evaluate("""() => {
          const c = document.querySelector('canvas'), ctx = c.getContext('2d');
          return ctx.getImageData(c.width/2-48,c.height/2-48,96,96).data
            .some((v,i)=>i%4===0 && v>48)
        }""")

    frame('0-216')
    expect(at('#model-y8s small')).to_have_text('定位正确')
    expect(at('#result')).to_contain_text('定位正确 16 张')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.evaluate("document.querySelector('#jumps').getBoundingClientRect().bottom <= innerHeight")
    assert page.evaluate("document.querySelector('canvas').clientHeight === document.querySelector('.stage').clientHeight")
    print(width, 'controls', page.evaluate("Math.ceil(document.querySelector('#jumps').getBoundingClientRect().bottom)"),
          'page', page.evaluate('document.body.scrollHeight'), flush=True)
    page.screenshot(path=root/f'view-{width}.png')
    jumps.nth(0).click()
    frame('0-188')
    expect(at('#zoom')).to_be_disabled()
    expect(at('#truth')).to_have_text('有烟')
    jumps.nth(1).click()
    frame('0-207')
    jumps.nth(2).click()
    frame('0-216')
    at('#zoom').click()
    saved = page.url
    assert 'zoom=1' in saved
    page.reload()
    frame('0-216')
    assert page.url == saved
    expect(at('#zoom')).to_have_text('查看全图')
    at('#ref').uncheck()
    at('#pred').uncheck()
    expect(at('#zoom')).to_be_disabled()
    page.reload()
    frame('0-216')
    for selector in ('#ref','#pred'):
        expect(at(selector)).not_to_be_checked()
        at(selector).check()
    at('#model-rt').click()
    expect(jumps.nth(2)).to_be_disabled()
    at('#which button').last.click()
    frame('1-180')
    expect(at('#model-y11n small')).to_have_text('定位正确')
    expect(at('#result')).to_contain_text('定位正确 6 张')
    jumps.nth(0).click()
    frame('1-176')
    at('#next').click()
    frame('1-177')
    page.keyboard.press('ArrowLeft')
    frame('1-176')
    at('#step').evaluate("""s=>{for(const i of [37,2,8,28,61,63]){
        s.value=i;s.dispatchEvent(new Event('input'))}}""")
    frame('1-223')
    expect(at('#next')).to_be_disabled()
    at('#step').fill('0')
    frame('1-160')
    expect(at('#prev')).to_be_disabled()
    expect(at('#truth')).to_have_text('无烟、无火')
    assert not errors, errors
    page.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(headless=True)
        for size in ((390,844),(807,636),(1280,820)):
            verify(chromium, Path(sys.argv[1]).resolve(), *size)
        chromium.close()
