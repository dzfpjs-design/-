"""Only run on the disposable, two-colour cross-file archive."""
import json
import os
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright


def main():
    url,a,b,restored = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for key in (a,b):
            page = browser.new_page(viewport=dict(width=807 if restored else 1280,height=720),locale='zh-CN')
            page.set_default_timeout(8500)
            page.goto(url)
            page.locator('#key').fill(key)
            page.locator('#login').click()
            image = page.locator('#frame')
            expect(image).to_be_visible()
            position = page.locator('#seek')
            note = page.locator('#note')
            if key==a and not restored:
                position.evaluate("e=>{ e.value=31; e.dispatchEvent(new Event('input')); }")
                expect(position).to_have_value('31')
                expect(page.locator('#forward')).to_be_enabled()
                page.locator('#forward').click()
                expect(position).to_have_value('32')
                note.fill('右侧云带')
                expect(page.locator('#status')).to_have_text('已保存')
                page.reload()
                expect(image).to_be_visible()
            expect(position).to_have_value('32' if key==a else '0')
            expect(note).to_have_value('右侧云带' if key==a else '')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            rgb = image.evaluate("""async i=>{
              await i.decode();
              const c=document.createElement('canvas').getContext('2d');
              c.drawImage(i,0,0);return [...c.getImageData(16,16,1,1).data]
            }""")
            assert rgb[2 if key==a else 0]>240
            if key==a and os.getenv('GA_SUMMER_DESK'):
                page.screenshot(path=str(Path(os.environ['GA_SUMMER_DESK'])/('restored.png' if restored else 'saved.png')))
            page.close()
        browser.close()


if __name__=='__main__':
    main()
