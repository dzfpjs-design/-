"""Chromium operator path for separate temporal hints; synthetic local camera frames."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


def _browser():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, folder, right, left, area = json.load(sys.stdin)
    output = Path(folder)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=807, height=636), locale='zh-CN',
                                timezone_id='Asia/Shanghai', service_workers='block')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.route('**/*', lambda route: route.continue_()
                   if urlsplit(route.request.url).netloc == urlsplit(url).netloc else route.abort())
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        card = page.locator('.iv-camera').first
        review = card.locator('.ivr-review')
        frame = review.locator('.ivr-frame')

        def button(name, root=page):
            return root.get_by_role('button', name=name, exact=True)

        def open_hints(count):
            button('智能体管理').click()
            button('视频值守').click()
            opener = card.get_by_role('button', name=re.compile('^画面复核与抽查'))
            expect(opener).to_contain_text(f'待核对 {count} 张')
            opener.click()
            expect(button(f'待核对 {count}', review)).to_have_attribute('aria-pressed', 'true')

        def check_photo(image, expected):
            # Hash the actual rendered blob, not a fresh GET to an API.
            expect(image).to_be_visible()
            assert image.evaluate("""async img => {
              await img.decode();
              const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
              const hash = await crypto.subtle.digest('SHA-256',bytes);
              return Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('');
            }""") == expected

        open_hints(3)
        expect(frame).to_contain_text('画面右侧 · 2 秒前同一位置也有疑点')
        check_photo(frame.locator('.ia-thumb img'), right)
        # The first right-hand frame was not retained. Never substitute the
        # left-hand photograph just because it arrived in the same batch.
        expect(button('前后对比', frame)).to_have_count(0)
        frame.screenshot(path=str(output/'right.png'))
        button('放大查看补查画面', frame).click()
        dialog = frame.locator('dialog[open]')
        check_photo(dialog.locator('img'), right)
        button('放大疑点', dialog).click()
        mark = dialog.locator('.ivr-cue')
        expect(mark).to_be_in_viewport(ratio=.98)
        image, rect = dialog.locator('img').bounding_box(), mark.bounding_box()
        for axis, dim, i in (('x', 'width', 0), ('y', 'height', 1)):
            assert abs(rect[axis] - image[axis] - area[i] * image[dim]) < 3
            assert abs(rect[dim] - (area[i+2]-area[i])*image[dim]) < 3
        page.screenshot(path=str(output/'right-zoom.png'))
        with page.expect_response(lambda r: r.request.method == 'POST' and r.url.endswith('/review')) as save:
            button('看不清', dialog).click()
        assert save.value.ok
        body = save.value.request.post_data_json
        assert (body['action'], body['label']) == ('hint_label', 'uncertain')
        expect(button('待核对 2', review)).to_have_attribute('aria-pressed', 'true')
        expect(frame).to_contain_text('画面左上方 · 2 秒前同一位置也有疑点')
        check_photo(frame.locator('.ia-thumb img'), left)
        frame.screenshot(path=str(output/'left.png'))
        page.set_viewport_size(dict(width=390, height=844))
        page.reload()
        open_hints(2)
        button('已核对 1', review).click()
        expect(button('看不清', frame)).to_have_attribute('aria-pressed', 'true')
        expect(frame).to_contain_text('画面右侧')
        check_photo(frame.locator('.ia-thumb img'), right)
        assert frame.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        frame.screenshot(path=str(output/'reopened-390.png'))
        assert not errors
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    import pytest
    from generic_agents.db import engine
    from tests import test_fire_temporal_locations as series
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_poll_area import _view
    from tests.test_industry_video import station  # noqa: F401
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires Chromium and built UI')
    def test_second_hint_on_open_review_and_after_reload(client, account, station, monkeypatch, tmp_path):  # noqa: F811
        monkeypatch.setattr(series, '_media', lambda i: _view(i, False))
        _, current, change, path, _ = series._stream(client, station, monkeypatch)
        right, left = (sha256(series._media(i)).hexdigest() for i in (6, 4))
        with _workbench(station, monkeypatch) as url:
            data = [url, account[0], account[1], str(tmp_path), right, left, series.RIGHT]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps(data),
                           text=True, check=True, timeout=90)
        engine().dispose()
        saved, = _ok(client.get(path+'?view=examined'))['frames']
        assert (saved['label'], saved['area']) == ('uncertain', series.RIGHT)
        link = path+'/hint/'+saved['id']
        assert sha256(client.get(link).content).hexdigest() == right
        assert current.staff.get(link).status_code == 403
        assert _ok(client.get(station[1]+'/alerts'))['total'] == 0
        assert _ok(client.get(station[1]+'/tasks'))['items'] == []
        _ok(change('stop'))
        assert client.get(link).status_code in (403, 404, 409)
