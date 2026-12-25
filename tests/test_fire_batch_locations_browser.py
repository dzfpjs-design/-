"""Two independent duty tasks from different frames in the same camera read."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlsplit


def journey():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, directory, digests, _ = json.load(sys.stdin)
    folder = Path(directory)
    resized = (folder/'resized').exists()
    originals = (folder/'originals').exists()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=807, height=636), locale='zh-CN')
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert not initial.value.json()['total']
        bell = page.locator('.ia-alert-toggle')
        cards = page.locator('section.ia-inbox button.ia-alert-item')
        sign = page.get_by_role('button', name='签收任务', exact=True)
        signed = page.locator('.ia-ack-done').first
        zoom = page.get_by_role('button', name='放大查看摄像头画面', exact=True)
        dialog = page.get_by_role('dialog', name='摄像头画面大图')

        def photo():
            expect(zoom.locator('rect[data-kind=primary]').first).to_be_visible()
            zoom.click(timeout=6000)
            original = dialog.locator('img')
            expect(original).to_be_in_viewport()
            data = original.evaluate("""async img => {
                await img.decode()
                const response = await fetch(img.src, {cache:'no-store'})
                if (!response.ok) throw new Error('Cannot retrieve the original')
                return Array.from(new Uint8Array(await response.arrayBuffer()))
            }""")
            if originals:
                expect(dialog.locator('.ia-smoke-box[data-kind=primary]').first).to_be_visible()
                assert dialog.evaluate('d=>d.scrollWidth<=d.clientWidth+1')
                dialog.get_by_role('button', name='关闭大图', exact=True).click()
                expect(dialog).to_be_hidden()
                return sha256(bytes(data)).hexdigest()
            side = '左侧' if sha256(bytes(data)).hexdigest() != digests[1] else '右侧'
            expect(page.locator('.ia-photo-zone')).to_have_text('画面' + side)
            small = resized and sha256(bytes(data)).hexdigest() == digests[2]
            expected = .18 if small else (.03 if side == '左侧' else .56)
            mark = dialog.locator('.ia-smoke-box[data-kind=primary]')
            expect(mark).to_be_visible()
            assert abs(mark.evaluate('n=>parseFloat(n.style.left)') - 100*expected) < .01
            if small:
                # The enlarged image must use the available space, even for a small source.
                expected_width = min(page.viewport_size['width'] - 56,
                                     (.96 * page.viewport_size['height'] - 126) * 4 / 3)
                bounds = original.bounding_box()
                assert abs(bounds['width'] - expected_width) < 1
                assert abs(bounds['height'] * 4 / 3 - bounds['width']) < 1
                assert abs(mark.evaluate('n=>parseFloat(n.style.width)') - 9) < .01
                if dest := os.environ.get('GA_FIRE_BATCH_SCREEN'):
                    page.screenshot(path=Path(dest)/'resized-zoom.png')
            dialog.get_by_role('button', name='关闭大图', exact=True).click()
            # Verify the thumbnail position against the visible (letterboxed) image.
            ratio = zoom.evaluate("""el => {
                const img=el.querySelector('img'), rect=img.getBoundingClientRect();
                const w=Math.min(rect.width,rect.height*img.naturalWidth/img.naturalHeight);
                return (el.querySelector('rect').getBoundingClientRect().left-rect.left-(rect.width-w)/2)/w
            }""")
            assert abs(ratio - expected) < .01
            expect(dialog).to_be_hidden()
            return sha256(bytes(data)).hexdigest()

        (folder/'ready').touch()
        seen = {}
        rounds = [(2, 807), (1, 390)]
        if len(digests) == 3:
            rounds.append((1, 390))
        for remaining, width in rounds:
            if len(seen) == 2:
                (folder/'signed-both').touch()
            if width == 390:
                page.set_viewport_size(dict(width=390, height=680))
            expect(bell).to_contain_text(f'待签收 {remaining}', timeout=45000 if originals else 18000)
            if bell.get_attribute('aria-expanded') == 'false':
                bell.click()
            expect(cards).to_have_count(remaining)
            # Open the separate investigation first, regardless of inbox order.
            card = cards.filter(has_text='单独核查') if remaining == 2 else cards
            if originals:
                # On a break the most recent scene can be delivered first.
                # Its predecessor is identified by capture time, not image side.
                card = cards.first
            expect(card).to_contain_text('待我签收')
            card.click()
            expect(sign).to_be_visible()
            if remaining == 2 and not originals:
                expect(page.locator('.ia-warn').filter(has_text='另一处')).to_be_visible()
            task_url = page.url
            task, = parse_qs(urlsplit(task_url).query)['task']
            if dest := os.environ.get('GA_FIRE_BATCH_SCREEN'):
                expect(zoom.locator('rect[data-kind=primary]').first).to_be_visible()
                name = ('resized' if resized else 'return') if len(seen) == 2 else f'batch-{width}'
                page.screenshot(path=Path(dest)/f'{name}.png')
            digest = photo()
            assert task not in seen and digest in digests and digest not in seen.values()
            if len(seen) == 2:
                assert digest == digests[2]
            seen[task] = digest
            sign.click()
            expect(signed).to_be_visible()
            # Reopen the exact task from the saved URL and re-fetch its evidence.
            # A poll from the signing screen can finish as reload begins.
            # Verify only the request issued by the reopened task.
            navigated = []
            page.once('framenavigated', lambda frame: navigated.append(frame))
            with page.expect_request(lambda req: bool(navigated) and req.frame == page.main_frame
                                     and req.url.endswith('/alerts') and req.method == 'GET') as after:
                page.reload()
            assert navigated == [page.main_frame]
            inbox = after.value.response()
            assert inbox is not None and inbox.ok and inbox.json()['total'] == remaining - 1
            expect(page).to_have_url(task_url)
            expect(signed).to_be_visible()
            expect(sign).to_have_count(0)
            assert photo() == digest
        assert not errors
        (folder/'opened.json').write_text(json.dumps(seen))
        browser.close()


if __name__ == '__main__':
    journey()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryTask
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_batch_locations import _read
    from tests.test_fire_continuity import alarms
    from tests.test_fire_wide_position import LEFT, RIGHT, SMALL_LEFT, watch, station, _media  # noqa: F401
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs the built duty UI and Chromium')
    @pytest.mark.parametrize('mode', ['automatic', 'requested', 'returning', 'resized', 'broken'])
    def test_sign_both_new_locations_in_one_read(client, account, station, watch,  # noqa: F811
                                                 monkeypatch, tmp_path, mode):
        wid, url, current, change, _ = station
        observe, _ = watch
        digests = [sha256(_media(i)).hexdigest() for i in (1, 2)]
        if mode in ('returning', 'resized'):
            digests.append(sha256(_media(4)).hexdigest())
        if mode == 'resized':
            (tmp_path/'resized').touch()
        with _duty_browser(client, account, station, monkeypatch, tmp_path,
                           late=digests, viewer=__file__) as (actor, proc):
            if mode == 'requested':
                _ok(change('check'))
            if mode == 'broken':
                from tests.test_fire_mixed_alarms import _read as mixed, _alarm, _break
                shots = [(serial, dict(_alarm(area, score), category='broad'))
                         for serial, area, score in [(1, LEFT, .91), (2, RIGHT, .81)]]
                first = mixed(wid, monkeypatch, [*shots, (3, _break('offline'))])
                assert current()['latest']['signal_status'] == 'missing'
            else:
                first = _read(wid, observe, 0, (1, LEFT, .91), (2, RIGHT, .81))
            if mode in ('returning', 'resized'):
                end = time.monotonic() + 35
                while not (tmp_path/'signed-both').exists():
                    assert proc.poll() is None and time.monotonic() < end
                    time.sleep(.05)
                assert _read(wid, observe, 35, (3, RIGHT, .84)) == first
                box = SMALL_LEFT if mode == 'resized' else LEFT
                assert len(_read(wid, observe, 70, (4, box, .80), (5, RIGHT, .97))) == 3
        _verify(client, station, tmp_path, actor, digests)

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs the built duty UI and Chromium')
    def test_both_lookbacks_have_their_own_original_and_receipt(client, account, station,  # noqa: F811
                                                               monkeypatch, tmp_path):
        from generic_agents import industry_video_worker as video
        from generic_agents.config import settings
        from generic_agents.models import Audit
        from tests.test_fire_adjacent import separated
        from tests.test_fire_continuous_watch import start
        from tests.test_industry_video import process

        wid, _, _ = start(client, station)
        digests = [sha256(_media(i)).hexdigest() for i in (1, 2)]
        calls = []
        def stream(gw, ch, deadline, validate, submit):
            time.sleep(.2)
            batch, rows, checks = separated(first=[.03,.2,.30,.6], second=[.56,.2,.89,.6])
            def infer(frames, context, pins, validate):
                calls.append((len(frames), bool(context.get('_check_pairs'))))
                return checks if calls[-1][1] else rows
            monkeypatch.setattr(video, 'infer', infer)
            submit(batch)
        monkeypatch.setattr(settings(), 'video_watch_adjacent', True)
        monkeypatch.setattr(video, 'read_segment', stream)
        with _duty_browser(client, account, station, monkeypatch, tmp_path,
                           late=digests, viewer=__file__) as (actor, _):
            assert video.watch_once(wid)
            assert calls == [(5, False), (4, True)]
            with Session(engine()) as db:
                frames = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.frame')).all()
                assert sorted((r.data['media_clock']['ordinal'], r.data['adjacent']['trigger_ordinal'])
                              for r in frames) == [(3, 4), (7, 8)]
            process(wid)
            process(wid)
        _verify(client, station, tmp_path, actor, digests)

    def _verify(client, station, tmp_path, actor, digests):  # noqa: F811
        wid, url, current, _, _ = station
        engine().dispose()
        opened = json.loads((tmp_path/'opened.json').read_bytes())
        tasks = alarms(wid)
        assert len(tasks) == len(digests) and set(tasks.values()) == set(opened)
        duty = client if _ok(client.get('/api/me'))['user_id'] == actor else current.staff
        for signal, task in tasks.items():
            frame = duty.get(f'{url}/tasks/{task}/frames/{signal}')
            assert frame.status_code == 200 and sha256(frame.content).hexdigest() == opened[task]
        with Session(engine()) as db:
            signed = db.scalars(select(IndustryTask).where(IndustryTask.id.in_(list(opened)),
                                IndustryTask.workspace_id == wid)).all()
            assert len(signed) == len(digests)
            assert all(t.status == 'in_progress' and t.accepted_by == actor for t in signed)

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1' or not os.getenv('GA_FIRE_WORKBENCH_IMAGES'),
                        reason='Requires the pinned alarm photos, outage image and local detectors')
    def test_archived_alarms_with_loss_and_replay(client, account, monkeypatch, tmp_path):
        from generic_agents.models import now
        from tests.test_fire_alarm_areas_browser import _picture
        from tests.test_industry_video import _station, process, worker

        # Deliberately composed sequence of unrelated captures, no claim of a real incident.
        first, second = _picture(False), _picture(True)
        lost = (Path(os.environ['GA_FIRE_WORKBENCH_IMAGES'])/'lost.jpg').read_bytes()
        assert sha256(lost).hexdigest() == '0e2378e5426e983855f087e677096eb37527c0c7983ab0b724a98f8b89c0e898'
        digests = [sha256(data).hexdigest() for data in (first, second)]
        (tmp_path/'originals').touch()
        def capture(*args):
            # Space the arrivals like successive video frames. Equal timestamps
            # are intentionally handled as stale by the actual detector.
            batch = []
            for raw in (first, lost, first, second):
                time.sleep(.04)
                batch.append((now(), raw))
            return batch

        monkeypatch.setattr(worker, 'capture', capture)
        for active in _station(client, account):
            wid, _, current, _, _ = active
            with _duty_browser(client, account, active, monkeypatch, tmp_path, late=digests,
                               viewer=__file__) as (actor, _):
                assert worker.watch_once(wid) and not current()['issue']
                assert current()['latest']['count'] == 4
                process(wid)
                process(wid)
            _verify(client, active, tmp_path, actor, digests)
