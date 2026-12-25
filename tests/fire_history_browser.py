"""Checks for the isolated Chromium runner, after opening a single pending hint."""
import re
import os
from pathlib import Path

from playwright.sync_api import expect


def check_history(page, frame, current_sha, history_shas, *, widths=(390, 807, 1280),
                  limited=False, failures=True, current_box=None, alarm=False, history_labels=None):
    """Verify actual image bytes and the selected areas, leaving the review untouched.

    Pass a single .ivr-frame (or .ia-camera-frame for an alarm), the current JPEG's SHA-256 and the
    historical JPEG hashes and optional labels newest first. Empty history is checked with [].
    """
    history_shas = list(history_shas)
    assert len(history_shas) <= 2
    route = r'/frames/' if alarm else r'/hint/'
    lookup_path = re.compile(route+r'[^/?]+/history$')
    image_path = re.compile(route+r'[^/?]+/history/[a-f0-9]{64}$')
    launch = frame.get_by_role('button', name='往日对照', exact=True)
    dialog = frame.get_by_role('dialog', name='往日对照', exact=True)
    expect(launch).to_be_enabled()
    expect(dialog).to_have_count(0)
    initial = page.viewport_size
    writes = []

    def monitor(request):
        if request.method not in ('GET', 'OPTIONS', 'HEAD') and (
                '/review' in request.url or '/tasks/' in request.url):
            writes.append(request.method)

    def press(name):
        dialog.get_by_role('button', name=name, exact=True).click()

    def lookup(action):
        with page.expect_response(lambda r: r.request.method == 'GET' and lookup_path.search(r.url)) as reply:
            action()
        assert reply.value.ok, reply.value.status
        if alarm:
            assert reply.value.url.endswith('/frames/'+frame.get_attribute('data-review-frame')+'/history')
        body = reply.value.json()
        assert body['limited'] is limited
        matches = body['matches']
        assert len(matches) == len(history_shas)
        assert all(row['label'] in ('smoke','clear') for row in matches)
        if history_labels is not None:
            assert [row['label'] for row in matches] == list(history_labels)
        expect(dialog).to_be_visible()
        expect(dialog.get_by_text('仅核对了部分往日记录', exact=True)).to_have_count(int(limited))
        return matches

    def verify(matches, *, exercise=False):
        photos = dialog.locator('.ivh-image img')
        if not history_shas:
            expect(dialog.get_by_text('未找到可对照的往日画面', exact=True)).to_be_visible()
            expect(photos).to_have_count(0)
            expect(dialog.get_by_text(re.compile('当次未见烟|当次有烟|查看当时结论|叠放对照'))).to_have_count(0)
            return
        expect(photos).to_have_count(1 + len(history_shas))
        captions = dialog.locator('figcaption b')
        current = '本次报警' if alarm else '本次待复核'
        hidden = [current, *(['往日画面']*len(history_shas))]
        revealed = [current, *('当次有烟' if row['label']=='smoke' else '当次未见烟' for row in matches)]
        expect(captions).to_have_text(hidden)
        expect(dialog).not_to_contain_text(re.compile('当次未见烟|当次有烟'))
        stamps = dialog.locator('time').evaluate_all('els=>els.map(e=>e.dateTime)')
        assert stamps[1:] == [row['at'] for row in matches]
        assert dialog.locator('time').evaluate_all("""els=>els.every((el,i)=>
            !i || Date.parse(el.dateTime)<=Date.parse(els[i-1].dateTime))""")
        date = frame.locator(':scope > div:last-child > small > time' if alarm else '.ivh-stamp > time')
        assert stamps[0] == date.first.get_attribute('datetime')
        actual = photos.evaluate_all("""els => Promise.all(els.map(async img => {
            await img.decode();
            const bytes = await (await fetch(img.src)).arrayBuffer();
            const digest = await crypto.subtle.digest('SHA-256', bytes);
            return Array.from(new Uint8Array(digest), b=>b.toString(16).padStart(2,'0')).join('');
        }))""")
        assert actual == [current_sha, *history_shas]
        boxes = [current_box, *(row['box'] for row in matches)]

        def check_boxes(expected):
            assert photos.evaluate_all("""(els,boxes) => els.every((el,i) => {
                const photo=el.getBoundingClientRect();
                const crop=el.parentElement.getBoundingClientRect();
                const region=el.nextElementSibling.getBoundingClientRect();
                return photo.width>0 && photo.height>0 && region.width>0 && region.height>0 &&
                  el.style.transform===els[0].style.transform &&
                  Math.abs(photo.width/photo.height - el.naturalWidth/el.naturalHeight)<.005 &&
                  region.left>=crop.left-1 && region.top>=crop.top-1 &&
                  region.right<=crop.right+1 && region.bottom<=crop.bottom+1 &&
                  (!boxes[i] || [region.left-photo.left,region.top-photo.top,
                  region.right-photo.left,region.bottom-photo.top]
                    .every((n,j)=>Math.abs(n-boxes[i][j]*(j%2?photo.height:photo.width))<1.1));
            })""", expected)

        check_boxes(boxes)
        expect(dialog.locator('.ivr-vote')).to_have_count(0)
        if not exercise:
            return
        press('查看当时结论')
        expect(captions).to_have_text(revealed)
        press('隐藏结论')
        expect(captions).to_have_text(hidden)
        full = dialog.get_by_role('button', name='查看全图', exact=True)
        if full.count():
            full.click()
            check_boxes(boxes)
            assert photos.evaluate_all("""els => els.every(el =>
                Math.abs(el.getBoundingClientRect().width-el.parentElement.clientWidth)<1)""")
            press('放大疑点')
            check_boxes(boxes)
        sources = photos.evaluate_all('els=>els.map(el=>el.src)')
        transform = photos.first.evaluate('el=>el.style.transform')
        press('叠放对照')
        expect(photos).to_have_count(1)
        switch = dialog.get_by_role('group',name='选择对照画面')
        expect(switch.get_by_role('button',name='本次')).to_have_attribute('aria-pressed','true')
        scene = dialog.locator('.ivh-scene')
        initial_bounds = scene.bounding_box()
        for i in [*range(1,len(sources)),0]:
            name = '往日 '+str(i) if i else '本次'
            press(name)
            expect(switch.get_by_role('button',name=name)).to_have_attribute('aria-pressed','true')
            expect(captions).to_have_text([hidden[i]])
            expect(photos).to_have_attribute('src',sources[i])
            expect(dialog.locator('time')).to_have_attribute('datetime',stamps[i])
            photos.evaluate('el=>el.decode()')
            assert photos.evaluate('el=>el.style.transform') == transform
            check_boxes([boxes[i]])
            if i:
                press('查看当时结论')
                expect(captions).to_have_text([revealed[i]])
                press('隐藏结论')
                expect(captions).to_have_text([hidden[i]])
            bounds = scene.bounding_box()
            assert all(abs(bounds[k]-initial_bounds[k])<1 for k in bounds)
        press('并排对照')
        expect(captions).to_have_text(hidden)
        check_boxes(boxes)

    def fail_once(pattern):
        def unavailable(route):
            route.fulfill(status=503, json={})

        page.route(pattern, unavailable, times=1)
        try:
            launch.click()
            expect(dialog.get_by_role('alert')).to_contain_text('无法读取对照画面')
            expect(dialog.locator('img')).to_have_count(0)
        finally:
            page.unroute(pattern, unavailable)
        verify(lookup(lambda: press('重试')))
        press('关闭对照')
        expect(dialog).to_have_count(0)

    page.on('request', monitor)
    try:
        for index, width in enumerate(widths):
            page.set_viewport_size(dict(width=width, height=636 if width==807 else 800))
            verify(lookup(launch.click), exercise=True)
            if folder := os.getenv('GA_HISTORY_OUTPUT'):
                Path(folder).mkdir(mode=0o700,exist_ok=True,parents=True)
                prefix = 'alarm-comparison' if alarm else 'comparison'
                page.screenshot(path=str(Path(folder)/f'{prefix}-{width}.png'))
            assert dialog.evaluate("""d=>d.scrollWidth<=d.clientWidth+1 &&
              [...d.querySelectorAll('button, figure, figcaption')].every(el=>{
                const rect=el.getBoundingClientRect();
                return rect.left>=0 && rect.right<=innerWidth+1 && el.scrollWidth<=el.clientWidth+1;
              })""")
            if index%2:
                page.keyboard.press('Escape')
            else:
                press('关闭对照')
            expect(dialog).to_have_count(0)
            expect(frame.locator('.ivh-dialog img')).to_have_count(0)
            expect(launch).to_be_enabled()
        if failures:
            fail_once(lookup_path)
            if history_shas:
                fail_once(image_path)
                verify(lookup(launch.click))
                page.evaluate("window.dispatchEvent(new Event('pagehide'))")
                expect(dialog).to_have_count(0)
                expect(frame.locator('.ivh-dialog img')).to_have_count(0)
                if len(history_shas)==2:
                    matches = lookup(launch.click)
                    verify(matches)
                    press('查看当时结论')
                    expect(dialog).to_contain_text(re.compile('当次有烟|当次未见烟'))
                    # Change only the earlier judgement, preserving the photos.
                    changed = [dict(row) for row in matches]
                    changed[-1]['label'] = 'clear' if changed[-1]['label']=='smoke' else 'smoke'
                    def correct(route):
                        route.fulfill(json={'matches':changed, 'limited':limited})
                    page.route(lookup_path,correct,times=1)
                    try:
                        expect(dialog.get_by_role('alert')).to_contain_text('对照记录已变化',timeout=23000)
                        expect(dialog.locator('img')).to_have_count(0)
                        expect(dialog).not_to_contain_text(re.compile('当次未见烟|当次有烟|隐藏结论'))
                    finally:
                        page.unroute(lookup_path,correct)
                    verify(lookup(lambda: press('重新查看')))
                    press('关闭对照')
        assert not writes
    finally:
        page.remove_listener('request', monitor)
        if initial:
            page.set_viewport_size(initial)


if __name__=='__main__':
    import json
    import sys
    from playwright.sync_api import sync_playwright

    desk,user,password,current,history,cue,*extra=json.load(sys.stdin)
    task_id, = extra or [None]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=1280,height=800),locale='zh-CN',timezone_id='Asia/Shanghai')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror',lambda error:errors.append(type(error).__name__))
        page.goto(desk+'&task='+task_id if task_id else desk)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        if task_id:
            expect(page).to_have_url(re.compile(r'[?&]task='+re.escape(task_id)+r'(?:&|$)'))
            frame = page.locator('.ia-camera-frame:has(.ivh-alarm)')
            expect(frame).to_have_count(1)
            inbox = page.locator('.ia-inbox[aria-label="紧急告警"]')
            if inbox.is_visible():
                page.keyboard.press('Escape')
            expect(inbox).not_to_be_visible()
        else:
            page.get_by_role('button',name='智能体管理',exact=True).click()
            page.get_by_role('button',name='视频值守',exact=True).click()
            review = page.locator('.iv-camera .ivr-review')
            review.get_by_role('button', name=re.compile('^画面复核与抽查')).click()
            hints = review.get_by_role('button', name=re.compile('^补查线索'))
            if hints.get_attribute('aria-pressed')!='true':
                hints.click()
            frame = review.locator('.ivr-frame')
        expect(frame).to_have_count(1)
        check_history(page,frame,current,history,current_box=cue,alarm=bool(task_id))
        assert not errors
        browser.close()
