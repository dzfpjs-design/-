"""Check original photos through the watch worker, database and built workbench."""
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


def _browser():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, digests, reason, destination = json.load(sys.stdin)
    count = len(digests)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=807, height=636),
                                locale='zh-CN', timezone_id='Asia/Shanghai')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))

        def button(name, root=page):
            return root.get_by_role('button', name=name, exact=True)

        def check_image(image, digest):
            # Read the displayed blob itself, not another request to the API.
            expect(image).to_be_visible()
            actual = image.evaluate("""async img => {
                await img.decode();
                const data = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256', data);
                return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
            }""")
            assert actual == digest

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        button('智能体管理').wait_for()
        if count > 1:
            page.reload()
        button('智能体管理').click()
        button('视频值守').click()
        card = page.locator('.iv-camera').first
        latest = card.locator('.iv-result')
        expect(latest.locator('strong')).to_contain_text('疑点')
        expect(latest).to_contain_text(reason)
        expect(latest).to_contain_text('2 帧' if count == 1 else '1 帧')
        expect(latest).not_to_contain_text(re.compile('未达告警线|已派单|已安排补查|上次留图|上次报警'))
        expect(latest.locator('.iv-alarm')).to_have_count(0)
        check_image(latest.locator('.ia-thumb img'), digests[0])
        opener = card.get_by_role('button', name=re.compile('^画面复核与抽查'))
        expect(opener).to_contain_text(f'待核对 {count} 张')
        card.screenshot(path=str(Path(destination)/f'hint-{count}-card.png'))
        opener.click()
        review = card.locator('.ivr-review')
        expect(button(f'待核对 {count}', review)).to_have_attribute('aria-pressed', 'true')
        expect(review.get_by_role('button', name=re.compile('^补查线索'))).to_have_attribute(
            'aria-pressed', 'true')
        frame = review.locator('.ivr-frame')
        for index, digest in enumerate(digests):
            if index:
                previous = frame.locator('time').get_attribute('datetime')
                button('下一张', review).click()
                expect(frame.locator('time')).not_to_have_attribute('datetime', previous)
            check_image(frame.locator('.ia-thumb img'), digest)
            button('放大查看补查画面', frame).click()
            dialog = frame.locator('dialog[open]')
            check_image(dialog.locator('img'), digest)
            if not index and count > 1:
                page.screenshot(path=str(Path(destination)/'hint-latest-open.png'))
            button('关闭大图', dialog).click()
            expect(dialog).to_have_count(0)
        assert not errors
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.models import now
    from tests.test_fire_continuous_watch import picture
    from tests.test_fire_hint_priority import _prediction, _raise_blocked
    from tests.test_industry_video import engine, process, station, worker, _station
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs browser and built workbench')
    def test_weak_then_stronger_hint_survive_relogin(client, station, account, monkeypatch, tmp_path):
        weak, quiet, stronger = (picture(color)[0][1] for color in ('gold', 'gray', 'blue'))
        predictions = {
            weak: _prediction(smoke_probability=.12, secondary_score=.82),
            quiet: _prediction(smoke_probability=.18, secondary_score=.10, category='insufficient'),
            stronger: _prediction(category='persistent', follow_up=True, support_count=2,
                                  follow_up_box=_prediction()['box'], reason='同一位置多次出现疑点，请核对画面。'),
        }
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        monkeypatch.setattr(worker, 'infer', lambda batch, *a: [dict(predictions[b]) for _, b in batch])
        _check(client, station, account, monkeypatch, tmp_path,
               [((weak, quiet), 'weak'), ((stronger,), 'persistent')])

    @pytest.mark.skipif(not (os.getenv('GA_FIRE_AWF') and os.getenv('GA_PLAYWRIGHT_PYTHON')),
                        reason='Needs the original ALERTWildfire archive and browser')
    def test_original_adjacent_photos_keep_secondary_detection(client, account, monkeypatch, tmp_path):
        # Two consecutive archive photos 28 seconds apart, grouped for one controlled poll.
        # Keep the actual dual detector and its ordinary thresholds.
        pair = [
            ('246eb6e3d1038e1d3740c0120cc85fb1e778accf3c0a5f5df46584810e74b26e',
             'bfffeec2b976338abf0e3c263baf3ebaf2aaa8d430535c6bb1675031238c4f48'),
            ('ebf436b8da895c09c8a284091103bedac2607511a0621bdd24630d10881501a1',
             '3da249483b2de0b003d157eba2334dc1ec7d4db6b71e23f7581f87900dfe4774'),
        ]
        batch = [(Path(os.environ['GA_FIRE_AWF'])/'objects'/(key+'.jpg')).read_bytes() for key,_ in pair]
        assert [sha256(photo).hexdigest() for photo in batch] == [digest for _,digest in pair]
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        for active in _station(client,account):
            _check(client, active, account, monkeypatch, tmp_path, [(batch, 'weak')])

    def _check(client, active, account, monkeypatch, tmp_path, polls):
        wid, url, current, _, _ = active
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                               lifespan='off', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            desk = f"{site}/setup/?view=industry&instance={url.split('/')[-1]}&workspace={wid}"
            digests = []
            for batch, expected in polls:
                if digests:
                    # Wait for normal polling: a manual check bypasses cooldown.
                    delay = (datetime.fromisoformat(current()['due']) - now()).total_seconds()
                    assert delay <= 11
                    time.sleep(max(0., delay)+.02)
                monkeypatch.setattr(worker, 'capture', lambda *a: [(now(), photo) for photo in batch])
                assert worker.watch_once(wid)
                process(wid)
                engine().dispose()
                digests.insert(0, sha256(batch[0]).hexdigest())
                row = current()
                latest = row['latest']
                assert not latest['alarm'] and latest['category'] == expected
                assert row['frame']['signal'] == latest['signal'] and row['pending_hints'] == len(digests)
                assert _ok(client.get(url+'/alerts'))['total'] == 0
                payload = [desk, account[0], account[1], digests, latest['reason'], str(tmp_path)]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                               text=True, input=json.dumps(payload), check=True, timeout=60)
            assert current()['pending_hints'] == len(polls)
        finally:
            server.should_exit = True
            thread.join(5)
