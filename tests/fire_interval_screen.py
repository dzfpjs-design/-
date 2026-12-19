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
        accesses=[]
        page.on('request',lambda r: accesses.append(r.url) if '/frames/' in r.url else None)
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
        # Test one unavailable endpoint without ever switching to an older substitute.
        def original(image):
            expect(image).to_be_visible()
            return image.evaluate("""async img=>{
                await img.decode();
                const bytes=await (await fetch(img.currentSrc)).arrayBuffer();
                const hash=await crypto.subtle.digest('SHA-256',bytes);
                return Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('');
            }""")

        last_id = None
        for i in range(len(files)):
            expect(frame).to_contain_text(f'{i+1} / {len(files)}')
            image = frame.locator('.ia-thumb img')
            key = original(image)
            if i==len(files)-1:
                last_id=accesses[-1]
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
        assert last_id and '/frames/' in last_id
        page.route(last_id, lambda route:route.fulfill(status=503, body=''), times=1)
        frame.get_by_role('button',name='首末对照').click()
        pair=page.locator('section[aria-label="首末对照"]')
        expect(pair).to_be_visible()
        first=pair.locator('.ia-camera-frame').first
        last=pair.locator('.ia-camera-frame').last
        retry=last.get_by_role('button',name='重试查看')
        expect(retry).to_be_visible()
        expect(last.locator('.ia-thumb img')).to_have_count(0)
        assert original(first.locator('.ia-thumb img'))==files[0]
        retry.click()
        expect(pair).to_contain_text('拍摄相隔 53 秒')
        for pane,label,pin in ((first,'首次报警画面',files[0]), (last,'最新报警画面',files[-1])):
            assert original(pane.locator('.ia-thumb img'))==pin
            expect(pane.locator('.ia-thumb-regions rect').first).to_be_visible()
            pane.get_by_role('button',name='放大查看'+label).click()
            dialog=page.get_by_role('dialog',name=label+'大图')
            assert original(dialog.locator('img').first)==pin
            dialog.get_by_role('button',name='关闭大图').click()
        controls=pair.get_by_role('group',name='切换对照画面')
        newest=controls.get_by_role('button',name='最新',exact=True)
        earlier=controls.get_by_role('button',name='上一张',exact=True)
        later=controls.get_by_role('button',name='下一张',exact=True)
        expect(later).to_be_disabled()
        for i in reversed(range(1,len(files)-1)):
            earlier.click()
            expect(controls).to_contain_text(f'{i+1} / {len(files)}')
            assert original(first.locator('.ia-thumb img'))==files[0]
            assert original(last.locator('.ia-thumb img'))==files[i]
            expect(last.locator('.ia-thumb-regions rect').first).to_be_visible()
        expect(earlier).to_be_disabled()
        later.click()
        assert original(last.locator('.ia-thumb img'))==files[2]
        pair.screenshot(path=str(Path(output)/'middle.png'))
        newest.click()
        assert original(last.locator('.ia-thumb img'))==files[-1]
        expect(newest).to_be_disabled()
        for width,height in [(390,844),(807,636),(1380,900)]:
            page.set_viewport_size({'width':width,'height':height})
            pair.scroll_into_view_if_needed()
            assert pair.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && document.body.scrollWidth<=innerWidth+1')
            pair.screenshot(path=str(Path(output)/f'pair-{width}.png'))
        pair.get_by_role('button',name='返回逐张查看').click()
        expect(frame).to_contain_text(f'{len(files)} / {len(files)}')
        assert original(frame.locator('.ia-thumb img'))==files[-1]
        page.reload()
        expect(bell).to_contain_text('待签收 1')
        # A refreshed tab may restore the incident before the alert popover opens.
        toggle=frame.get_by_role('button',name='首末对照')
        entry=page.locator('.ia-alert-item:enabled')
        expect(toggle.or_(entry).first).to_be_visible(timeout=12000)
        if not toggle.is_visible():
            entry.click()
        frame.get_by_role('button',name='首末对照').click()
        assert original(first.locator('.ia-thumb img'))==files[0]
        assert original(last.locator('.ia-thumb img'))==files[-1]
        assert not errors
        browser.close()


if __name__=='__main__':
    inspect()
