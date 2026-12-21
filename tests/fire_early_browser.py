"""Exercise the generated, private first-visible viewer in local Chromium."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright


def loaded(page):
    page.wait_for_function("""() => !document.getElementById('scene').hidden &&
        document.getElementById('photo').complete && document.getElementById('photo').naturalWidth>0""")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")


def inspect(path, screenshots):
    errors, remote = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for w, h in [(1280,820),(807,636),(390,844)]:
            page = browser.new_page(viewport=dict(width=w,height=h))
            page.set_default_timeout(5000)
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            page.on('request', lambda r: remote.append(r.url) if not r.url.startswith('file:') else None)
            page.goto(path.as_uri())
            loaded(page)
            assert page.locator('#goto>option').count()==109
            assert page.locator('#method>option').count()==8
            assert page.locator('#prev').is_disabled()
            for option in page.locator('#method option').all():
                page.select_option('#method', option.get_attribute('value'))
                loaded(page)
            page.select_option('#method', 'temporal')
            page.select_option('#filter', 'better')
            assert page.is_visible('#empty')
            page.click('#reset')
            page.select_option('#method', 'terrain')
            page.select_option('#filter', 'added')
            loaded(page)
            assert page.locator('#goto>option').count()==1
            assert '0.333' in page.inner_text('#result')
            assert page.locator('.reference').count()==page.locator('.detection').count()==1
            assert '120 秒' in page.inner_text('#meta')
            page.click('#zoom')
            assert page.locator('#photo').bounding_box()['width'] > page.locator('#frame').bounding_box()['width']
            if screenshots:
                page.screenshot(path=str(screenshots/f'position-{w}.png'))
            first = page.locator('#photo').get_attribute('src')
            page.click('#left')
            loaded(page)
            assert page.locator('.mark').count()==0
            prior = page.locator('#photo').get_attribute('src')
            assert first != prior
            page.reload()
            loaded(page)
            assert page.locator('#photo').get_attribute('src') == prior
            assert page.inner_text('#zoom') == '恢复全图'
            page.click('#right')
            loaded(page)
            page.uncheck('#boxes')
            loaded(page)
            assert page.locator('.mark').count()==0
            page.check('#boxes')
            page.select_option('#filter', 'yes')
            loaded(page)
            assert page.locator('#goto>option').count()==26
            page.select_option('#goto','3')
            loaded(page)
            assert page.inner_text('#position')=='4 / 26'
            page.click('#prev')
            page.click('#next')
            loaded(page)
            assert page.inner_text('#position')=='4 / 26'
            if screenshots:
                page.screenshot(path=str(screenshots/f'hit-{w}.png'))
            page.select_option('#filter','unknown')
            loaded(page)
            assert page.locator('#goto>option').count()==7
            assert page.locator('.reference').count()==0
            assert page.evaluate('document.documentElement.scrollHeight <= innerHeight')
            page.select_option('#method','assisted')
            page.select_option('#filter','better')
            loaded(page)
            assert page.locator('#goto>option').count()==6
            page.click('#zoom')
            if screenshots:
                page.screenshot(path=str(screenshots/f'gain-{w}.png'))
            page.select_option('#filter','early')
            loaded(page)
            options = page.locator('#goto>option').count()
            assert options >= 3
            found = False
            for n in range(options):
                page.select_option('#goto',str(n))
                loaded(page)
                if '原图有标注' in page.inner_text('#result') and '59 秒' in page.inner_text('#meta'):
                    found = True
                    break
            assert found
            page.click('#zoom')
            page.reload()
            loaded(page)
            assert page.locator('#early').get_attribute('aria-pressed')=='true'
            assert page.locator('.mark').count()==2
            if screenshots:
                page.screenshot(path=str(screenshots/f'earlier-{w}.png'))
            page.click('#right')
            loaded(page)
            assert page.is_visible('#early')
            page.click('#early')
            loaded(page)
            assert '原图有标注' in page.inner_text('#result')
            page.select_option('#method','temporal')
            loaded(page)
            assert page.is_hidden('#early') and page.input_value('#filter')=='all'
            page.close()
        browser.close()
    assert not errors and not remote, (errors[:1],len(remote))
    print('Verified 3 viewports, 8 methods, comparison, controls and reload; no remote requests')


if __name__=='__main__':
    inspect(Path(sys.argv[1]).resolve(),Path(sys.argv[2]) if len(sys.argv)>2 else None)
