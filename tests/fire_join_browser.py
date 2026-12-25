"""Run only against the isolated local server started by test_fire_join_smoke."""
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


def main():
    url, user, password, identity, checksum, folder, untimed = json.load(sys.stdin)
    assert urlparse(url).hostname == '127.0.0.1'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1280,height=800), locale='zh-CN')
        page.set_default_timeout(9000)
        errors = []
        page.on('pageerror',lambda err:errors.append(type(err).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        review = page.locator('.iv-camera .ivr-review')
        frame = review.locator('.ivr-frame')
        shortcut = review.get_by_role('button', name=re.compile('^核对大范围疑点' if untimed else '^核对多帧疑点'))
        modal = frame.locator('.ia-photo dialog[open]')

        def enter():
            page.get_by_role('button', name='智能体管理', exact=True).click()
            page.get_by_role('button', name='视频值守', exact=True).click()

        def check_photo():
            frame.locator('.ia-thumb').click()
            expect(modal).to_be_visible()
            # The preview reuses the already authorized thumbnail blob.
            digest = modal.locator('.ivr-canvas img').evaluate("""async img => {
                const bytes = await (await fetch(img.src)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256', bytes);
                return Array.from(new Uint8Array(hash), b=>b.toString(16).padStart(2,'0')).join('');
            }""")
            assert digest == checksum
            expect(modal.locator('.ivr-region,.ivr-cue')).to_have_count(0)

        enter()
        expect(shortcut).to_be_visible()
        review.screenshot(path=str(Path(folder)/'shortcut.png'))
        shortcut.click()
        expect(frame.locator('.ivr-wide')).to_contain_text(
            '单张画面有大范围疑点' if untimed else '3 张画面出现大范围疑点')
        for w in (1280,390):
            page.set_viewport_size(dict(width=w,height=800))
            expect(frame.locator('.ia-thumb img')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            frame.screenshot(path=str(Path(folder)/f'frame-{w}.png'))
        check_photo()
        with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/review')) as response:
            modal.get_by_role('button',name='有烟',exact=True).click()
        assert response.value.ok
        body = response.value.request.post_data_json
        assert (body['action'],body['frame_id'],body['label']) == ('hint_label',identity,'smoke')
        assert 'region' not in body
        expect(review).to_contain_text('已记录未报警的烟雾画面')
        page.reload()
        enter()
        review.get_by_role('button',name=re.compile('^画面复核与抽查')).click()
        expect(shortcut).to_have_count(0)
        review.get_by_role('button',name=re.compile('^补查线索')).click()
        review.get_by_role('button',name='有烟 1',exact=True).click()
        expect(frame.locator('.ivr-wide')).to_have_count(0)
        check_photo()
        expect(modal.get_by_role('button',name='有烟',exact=True)).to_have_attribute('aria-pressed','true')
        assert not errors
        browser.close()


if __name__=='__main__':
    main()
