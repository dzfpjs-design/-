"""Two open Brison gateway JPEGs, real local models, and a controlled replay clock.

The original 240-second capture interval is preserved. The second picture
is a visual comparison, never a second model vote for the referred region.
"""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


def _compare():
    from playwright.sync_api import expect, sync_playwright

    desk, user, password, output, child, hashes, reference, revoked = json.load(sys.stdin)
    folder = Path(output)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=807, height=636), locale='zh-CN',
                                service_workers='block')
        page.set_default_timeout(12000)
        page.route('**/*', lambda r: r.continue_() if urlsplit(r.request.url).netloc ==
                   urlsplit(desk).netloc else r.abort())
        errors, submitted = [], []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.on('request', lambda req: submitted.append(req.method) if
                req.method == 'POST' and urlsplit(req.url).path.endswith('/area-dispatch') else None)
        page.goto(desk + '&task=' + child)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        origin = page.locator('.ia-area-origin')
        later = origin.locator('.ia-area-followup')
        dialog = page.locator('dialog.ia-area-compare[open]')
        pair = dialog.locator('.ifo-pair')

        def button(label, scope=dialog):
            return scope.get_by_role('button', name=label, exact=True)

        def snapshot(node, name):
            assert node.evaluate("""e => e.scrollWidth <= e.clientWidth+1 &&
                e.getBoundingClientRect().left >= -1 && e.getBoundingClientRect().right <= innerWidth+1""")
            node.screenshot(path=str(folder / f'followup-{name}.png'))

        def verify_pair():
            images = pair.locator('figure img')
            expect(images).to_have_count(2)
            actual = images.evaluate_all("""async imgs => Promise.all(imgs.map(async img => {
                await img.decode()
                const bytes = await (await fetch(img.currentSrc)).arrayBuffer()
                const hash = await crypto.subtle.digest('SHA-256', bytes)
                return Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('')
            }))""")
            assert actual == hashes
            second = pair.locator('figure').nth(1)
            expect(second).to_contain_text('上次位置')
            expect(second.locator('.ifo-box[aria-label="上次位置"]')).to_have_count(1)
            expect(second.locator('.ifo-box')).to_be_in_viewport()

        for width, height in [(807, 636), (390, 844)]:
            if width == 390:
                page.set_viewport_size(dict(width=width, height=height))
                page.reload()
            expect(origin).to_contain_text('核查位置 2', timeout=15000)
            expect(page).to_have_url(re.compile(r'[?&]task=' + re.escape(child) + r'(?:&|$)'))
            inbox = page.locator('.ia-inbox[aria-label="紧急告警"]')
            if inbox.is_visible():
                page.keyboard.press('Escape')
            expect(inbox).not_to_be_visible()
            if revoked:
                expect(origin).to_contain_text('原图暂不可用')
                expect(origin.locator('img')).to_have_count(0)
                expect(later).to_have_count(0)
                expect(button('前后对照', origin)).to_have_count(0)
                snapshot(origin, f'revoked-{width}')
                continue
            expect(later).to_contain_text(re.compile(r'相隔\s*4\s*分'))
            with page.expect_response(lambda res: res.request.method == 'GET' and
                                      urlsplit(res.url).path.endswith(reference)) as access:
                button('前后对照', later).click()
            assert access.value.ok
            expect(dialog).to_be_visible()
            expect(pair.locator('.ifo-port[data-zoomed="true"]')).to_have_count(2)
            verify_pair()
            snapshot(dialog, f'position-{width}')
            button('全图').click()
            expect(pair.locator('.ifo-port[data-zoomed="true"]')).to_have_count(0)
            verify_pair()
            snapshot(dialog, f'full-{width}')
            button('放大上次位置').click()
            expect(pair.locator('.ifo-port[data-zoomed="true"]')).to_have_count(2)
            button('关闭').click()
            expect(dialog).not_to_be_visible()
        assert not errors and not submitted
        browser.close()


if __name__ == '__main__':
    _compare()
else:
    import pytest
    from sqlalchemy import func, select, update
    from sqlalchemy.orm import Session
    from generic_agents import models, media_monitor
    from generic_agents.db import engine
    from generic_agents.industry_automation import IndustryAlarm
    from generic_agents.industry_task_models import IndustryTask
    from tests import test_fire_area_dispatch_browser as dispatch
    from tests.test_fire_alarm_areas import item
    from tests.test_fire_alarm_areas_browser import _picture
    from tests.test_fire_area_dispatch_browser import brison_station  # noqa: F401
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import process, worker
    from tests.test_setup_trial import _ok

    def _brison():
        # Source timestamps, not dates of fires or local detection times.
        first = _picture(True)
        key = '650811b441550ccaae964456c683e9802c403b5f17ff011d3d1e090d0378a254'
        root = Path(os.environ['GA_FIRE_RESEARCH']) / '远近烟羽同屏-1219/archive'
        second = (root / key / '0.jpg').read_bytes()
        assert sha256(second).hexdigest() == '5faff5825a09cdd8e30f35230106263cc666983ad4548aee3be05bce4fb6b41c'
        return (1711011075, first), (1711011315, second)

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Requires Brison replay and Chromium')
    @pytest.mark.parametrize('provider', ['cpu','coreml'])
    def test_followup_keeps_the_original_location_without_an_extra_vote(
            client, account, brison_station, monkeypatch, tmp_path, provider):  # noqa: F811
        # brison_station wraps _station with the real model pins and worker.
        wid, base, current, change, _ = brison_station
        (first_time, first), (next_time, second) = _brison()
        elapsed = timedelta(seconds=next_time - first_time)
        assert elapsed == timedelta(seconds=240)
        start = models.now() + timedelta(seconds=1)

        class Clock(datetime):
            at = start

            @classmethod
            def now(cls, tz=None):
                return cls.at.astimezone(tz)

        monkeypatch.setattr(models, 'datetime', Clock)
        monkeypatch.setattr(media_monitor, 'clock', lambda db: models.now())

        def poll(stamp, raw):
            Clock.at = stamp

            def capture(*args):
                Clock.at = stamp + timedelta(milliseconds=250)
                return [(stamp, raw)]

            monkeypatch.setattr(worker, 'capture', capture)
            assert worker.watch_once(wid)
            camera = current()
            assert not camera['issue']
            latest = camera['latest']
            assert latest['alarm'] and not latest['degraded'] and not latest.get('processor_issue')
            assert datetime.fromisoformat(latest['at']) == stamp
            signal = latest['signal']
            # The queue scheduler uses the actual PostgreSQL wall clock.
            with Session(engine()) as db, db.begin():
                db.execute(update(models.Job).filter_by(workspace_id=wid, status='queued',
                           kind='process_observation').values(available_at=func.clock_timestamp()))
            process(wid)
            with Session(engine()) as db:
                task = db.scalars(select(IndustryAlarm.task_id).filter_by(
                    workspace_id=wid, signal_id=signal)).one()
                assert db.get(models.Observation, signal).observed_at == stamp
            return signal, task

        first_signal, parent = poll(start, first)
        original = base + '/tasks/' + parent
        who, actor, login = dispatch._login(client, current.staff, account, original)
        regions = item(who, original, first_signal)['smoke_regions']
        assert [r['kind'] for r in regions] == ['primary', 'primary']
        hashes = [sha256(picture).hexdigest() for picture in (first, second)]
        browser = os.environ['GA_PLAYWRIGHT_PYTHON']
        with _workbench(brison_station, monkeypatch) as desk:
            # Sign the original alarm, open position two, dispatch once and
            # acknowledge the new task using the workbench's actual controls.
            params = [desk, *login, str(tmp_path), 807, parent, None, hashes[0]]
            child = subprocess.check_output([browser, dispatch.__file__], input=json.dumps(params),
                                            text=True, timeout=90).strip()
        child_path = base + '/tasks/' + child
        before = _ok(who.get(child_path))['incident_evidence']
        assert before['items'] == [] and before['total'] == 0
        assert 'followup' not in before['area_origin']
        later_signal, later_task = poll(start + elapsed, second)
        # The same leading plume remains on the original alarm track. The
        # manually assigned second location must never absorb the next frame.
        assert later_task == parent and child != parent and first_signal != later_signal
        later_path = base + '/tasks/' + later_task
        reference = child_path + '/area-reference/' + first_signal + '/2/' + later_signal
        reading = item(who, later_path, later_signal)
        assert sum(r['kind'] == 'primary' for r in reading['smoke_regions']) == 1
        assert 'area_dispatch' not in reading
        assert who.get(later_path + '/frames/' + later_signal).content == second
        assert who.get(reference).content == second
        assert who.get(child_path + '/frames/' + later_signal).status_code == 404
        engine().dispose()
        evidence = _ok(who.get(child_path))['incident_evidence']
        assert evidence['items'] == [] and evidence['total'] == 0
        origin = evidence['area_origin']
        assert origin['available'] and origin['task_id'] == parent and origin['number'] == 2
        later = origin['followup']
        assert (later['source_task_id'], later['frame'], later['seconds']) == (later_task, later_signal, 240)
        assert datetime.fromisoformat(later['observed_at']) == start + elapsed
        assert later['box'] == origin['regions'][1]['box'] == regions[1]['box']

        def visit(revoked):
            with _workbench(brison_station, monkeypatch) as desk:
                params = [desk, *login, str(tmp_path), child, hashes, reference, revoked]
                subprocess.run([browser, __file__], input=json.dumps(params), text=True, check=True, timeout=90)

        visit(False)
        engine().dispose()
        assert _ok(who.get(child_path))['incident_evidence']['area_origin'] == origin
        _ok(change('stop'))
        engine().dispose()
        assert who.get(child_path + '/area-photo').status_code == 404
        # The parent can retain access to historical alarm photos. The child
        # must lose both its reference grants when monitoring is disabled.
        assert who.get(reference).status_code == 404
        revoked = _ok(who.get(child_path))['incident_evidence']['area_origin']
        assert revoked == dict(task_id=parent, number=2, available=False)
        visit(True)
        engine().dispose()
        with Session(engine()) as db:
            records = db.execute(select(IndustryAlarm.signal_id, IndustryAlarm.task_id)
                                 .filter_by(workspace_id=wid)).all()
            assert len(records) == 2 and dict(records) == {first_signal: parent, later_signal: later_task}
            tasks = {t.id: t for t in db.scalars(select(IndustryTask).filter_by(workspace_id=wid))}
            assert set(tasks) == {parent, child}
            assert tasks[parent].accepted_by == tasks[child].accepted_by == actor
            assert tasks[parent].status == tasks[child].status == 'in_progress'
