"""Exercise the active case, including byte identity after a new browser load."""
import json
import re
from pathlib import Path
import sys


def inspect():
    from playwright.sync_api import sync_playwright,expect
    address,username,secret,files,output = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width':1130,'height':860},locale='zh-CN')
        errors = []
        page.on('pageerror',lambda exc:errors.append(type(exc).__name__))
        page.goto(address)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(secret)
        page.locator('form button').first.click()
        bell = page.locator('.ia-alert-toggle')
        expect(bell).to_contain_text('待签收 1')
        page.reload()
        expect(bell).to_contain_text('待签收 1')
        expect(page.locator('.ia-alert-item')).to_have_count(1)
        page.locator('.ia-alert-item').click()
        frame = page.locator('.ia-camera-frame').first
        next_one = frame.get_by_role('button',name='下一张观测画面')
        seen = set()
        for i in range(len(files)):
            expect(frame).to_contain_text(f'{i+1} / {len(files)}')
            image = frame.locator('.ia-thumb img')
            expect(image).to_be_visible()
            key = image.evaluate("""async img=>{
                await img.decode();
                const data = await (await fetch(img.currentSrc)).arrayBuffer();
                const bytes = await crypto.subtle.digest('SHA-256',data);
                return Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
            }""")
            expect(frame.locator('time')).to_have_text(re.compile(r'\d{2}:\d{2}:\d{2}$'))
            assert key==files[i] and key not in seen
            seen.add(key)
            if not i:
                assert key==files[0]
                frame.screenshot(path=str(Path(output)/'first.png'))
            if i<len(files)-1:
                next_one.click()
        expect(next_one).to_be_disabled()
        page.set_viewport_size({'width':390,'height':844})
        frame.scroll_into_view_if_needed()
        assert frame.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
        frame.screenshot(path=str(Path(output)/'last.png'))
        assert not errors
        browser.close()


if __name__=='__main__':
    inspect()
