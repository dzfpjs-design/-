"""Two independent camera alarms, one explicitly shared dispatch, and a reversible handoff."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


def browser_case():
    from playwright.sync_api import expect, sync_playwright
    (site, workspace, base, cookies, older, newer, originals, width,
     review_only, stopped, late, untouched, rapid) = json.load(sys.stdin)
    app = base.removesuffix('/tasks/')
    desk = f"{site}/setup/?view=industry&instance={app.split('/')[-1]}&workspace={workspace}"
    output = os.getenv('GA_DISPATCH_OUTPUT')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=width, height=840), locale='zh-CN', timezone_id='Asia/Shanghai')
        page.context.add_cookies([dict(name=k, value=v, url=site) for k, v in cookies.items()])
        page.set_default_timeout(11000)
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        bell = page.locator('.ia-alert-toggle')
        dialog = page.get_by_role('dialog', name='报警画面对比')
        group = page.locator('.ia-dispatch-group')
        launch = page.locator('.ia-pair-launch')
        accept = page.get_by_role('button', name='签收任务', exact=True)

        def button(name, scope=dialog):
            return scope.get_by_role('button', name=name, exact=True)

        def current(task):
            expect(page).to_have_url(re.compile(r'[?&]task='+re.escape(task)+r'(?:&|$)'))

        def queue(count):
            pending = '待签收 '+str(count+len(untouched))
            expect(bell).to_contain_text(pending, timeout=15000)
            inbox = page.locator('.ia-inbox[aria-label="紧急告警"]')
            # A task change can close the old inbox while the next one opens.
            # Escape is safe in either state and never signs an acknowledgement.
            if inbox.is_visible():
                page.keyboard.press('Escape')
            expect(inbox).not_to_be_visible()
            expect(bell).to_have_attribute('aria-expanded', 'false')
            expect(bell).to_contain_text(pending)

        def snapshot(element, label):
            expect(element).to_be_visible()
            assert element.evaluate("""e => e.scrollWidth <= e.clientWidth + 1 &&
                e.getBoundingClientRect().left >= -1 && e.getBoundingClientRect().right <= innerWidth+1""")
            if output:
                Path(output).mkdir(parents=True, exist_ok=True)
                element.screenshot(path=str(Path(output)/f'{label}-{width}.png'))

        def verify_pictures(start=0):
            photos = dialog.locator('.ia-pair-pane .ia-thumb img')
            expect(photos).to_have_count(2)
            digests = photos.evaluate_all("""async images => Promise.all(images.map(async img => {
                await img.decode();
                const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256',bytes);
                return Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('');
            }))""")
            expected = [item[1] for item in originals[start:start+2]]
            assert digests == (expected[::-1] if late else expected)
            captions = dialog.locator('.ia-pair-caption')
            if late:
                expect(dialog).to_contain_text('较早画面后到')
                expect(captions.nth(0)).to_contain_text('后接警')
                expect(captions.nth(1)).to_contain_text('先接警')
            if rapid:
                expect(dialog).to_contain_text('画面相隔 267 毫秒')
                expect(captions.nth(0)).to_contain_text('视野待核')
                expect(captions.nth(1)).to_contain_text('视角已变化')
            if late or rapid:
                expect(dialog).to_contain_text('画面相隔')
                for i in (0, 1):
                    expect(captions.nth(i).locator('time')).to_contain_text('采集')
                times = captions.locator('time').evaluate_all('els=>els.map(el=>Date.parse(el.dateTime))')
                assert times[0] < times[1]
                if times[1]-times[0] < 1000:
                    expect(dialog).to_contain_text('毫秒')

        def read(path):
            response = page.request.get(site+path, headers={'X-Workspace-ID': workspace})
            assert response.ok, response.status
            return response.json()

        def verify_saved(joined):
            pending = read(app+'/alerts')
            remaining = set(untouched) | ({older} if joined else {older, newer})
            assert pending['total'] == len(remaining)
            assert {task['id'] for task in pending['items']} == remaining
            for task, role in ((older, 'primary'), (newer, 'secondary')):
                detail = read(base+task)
                if joined:
                    relation = detail['dispatch_group']
                    assert relation['role'] == role
                    assert (relation['primary'], relation['secondary']) == (older, newer)
                else:
                    assert not detail.get('dispatch_group')
                assert detail['can_handle'] == (not joined or task == older)
                assert bool((detail.get('alert') or {}).get('waiting')) == (not joined or task == older)
            comparison = read(base+older+'/camera-pairs/'+newer)
            assert comparison['decision'] == 'same'
            assert [(t['task'], t['frame']) for t in comparison['items']] == [
                (older, originals[0][0]), (newer, originals[1][0])]

        def confirm(name, decision):
            with page.expect_response(lambda r: r.request.method == 'POST' and '/camera-pairs/' in r.url) as saved:
                button(name).click()
            assert saved.value.ok, saved.value.status
            assert saved.value.request.post_data_json['decision'] == decision

        triple = len(originals)==3
        def switch(name,start):
            # Keep the native modal, but re-read both authorized photos on each switch.
            node = dialog.element_handle()
            button(name).click()
            expect(button(name)).to_have_attribute('aria-pressed','true')
            assert node.evaluate('e=>e.isConnected && e.open')
            current(newer)
            verify_pictures(start)

        page.goto(desk+'&task='+newer)
        if stopped:
            queue(1)
            expect(group).to_have_attribute('data-role', 'secondary')
            button('恢复独立处置', group).click()
            expect(dialog).to_contain_text('暂无可对比的原图')
            expect(dialog.locator('img')).to_have_count(0)
            snapshot(dialog, '停用后恢复')
            confirm('确认恢复', 'split')
            expect(dialog).not_to_be_visible()
            queue(2)
            page.reload()
            queue(2)
            expect(group).to_have_count(0)
            expect(accept).to_be_enabled()
            assert not read(base+older+'/camera-pairs/'+newer)['items']
            assert not errors
            browser.close()
            return
        queue(2)
        if rapid:
            bell.click()
            hint = page.locator('.ia-inbox .ia-alert-item small').filter(has_text='同机位画面相隔 267 毫秒')
            expect(hint).to_have_count(1)
            expect(hint).to_be_visible()
            page.keyboard.press('Escape')
            expect(bell).to_have_attribute('aria-expanded','false')
            expect(launch).to_contain_text('画面相隔 267 毫秒')
        if triple:
            expect(launch).to_have_count(2)
            launch = launch.filter(has_text='对比上次报警')
        expect(launch).to_contain_text('对比先接警画面' if late else '对比上次报警')
        launch.click()
        verify_pictures()
        if late:
            snapshot(dialog, 'late')
        if review_only:
            snapshot(dialog, 'rapid' if rapid else '报警原图')
            expect(button('合并处置')).to_have_count(0)
            button('关闭对比').click()
            expect(dialog).not_to_be_visible()
            queue(2)
            assert not read(base+newer+'/camera-pairs/'+older)['decision']
            assert not errors
            browser.close()
            return
        confirm('同一火情', 'same')
        expect(button('合并处置')).to_be_enabled()
        verify_saved(False)
        button('合并处置').click()
        if triple:
            expect(button('下一组')).to_be_disabled()
        button('取消').click()
        verify_saved(False)
        if triple:
            switch('下一组',1)
            expect(button('合并处置')).to_have_count(0)
            saved_requests = []
            def lose_reply(route):
                if route.request.method!='POST':
                    return route.continue_()
                saved_requests.append(route.request.post_data_json)
                if len(saved_requests)==1:
                    assert route.fetch().ok
                    return route.fulfill(status=503,json={})
                route.continue_()
            page.route('**/camera-pairs/'+untouched[0],lose_reply)
            button('同一火情').click()
            expect(button('重试保存')).to_be_enabled()
            expect(button('上一组')).to_be_disabled()
            confirm('重试保存','same')
            assert len(saved_requests)==2 and saved_requests[0]==saved_requests[1]
            expect(dialog).to_contain_text('分开处置')
            expect(button('合并处置')).to_be_enabled()
            snapshot(dialog,'third')
            switch('上一组',0)
            expect(button('合并处置')).to_be_enabled()
            verify_saved(False)
        button('合并处置').click()
        snapshot(dialog, 'join')
        confirm('确认合并', 'join')
        current(older)
        expect(group).to_have_attribute('data-role', 'primary')
        queue(1)
        page.reload()
        queue(1)
        expect(group).to_have_attribute('data-role', 'primary')
        expect(accept).to_be_enabled()
        verify_saved(True)
        snapshot(group, 'primary')
        button('查看合并的报警', group).click()
        current(newer)
        expect(group).to_have_attribute('data-role', 'secondary')
        expect(accept).to_have_count(0)
        snapshot(group, 'secondary')
        if triple:
            page.locator('.ia-pair-launch').filter(has_text='对比下次报警').click()
            verify_pictures(1)
            expect(dialog).to_contain_text('分开处置')
            expect(button('合并处置')).to_have_count(0)
            switch('上一组',0)
            expect(dialog).to_contain_text('已合并处置')
            button('恢复独立处置').click()
            expect(button('下一组')).to_be_disabled()
        else:
            button('恢复独立处置', group).click()
        verify_pictures()
        expect(button('撤销标记')).to_have_count(0)
        snapshot(dialog, 'restore')
        confirm('确认恢复', 'split')
        expect(dialog).not_to_be_visible()
        expect(group).to_have_count(0)
        queue(2)
        page.reload()
        queue(2)
        current(newer)
        expect(accept).to_be_enabled()
        expect(group).to_have_count(0)
        verify_saved(False)
        if triple:
            available = read(base+newer+'/camera-pairs/'+untouched[0])
            assert available['decision']=='same' and available['dispatch']['state']=='available'
        assert not errors
        browser.close()


if __name__ == '__main__':
    browser_case()
else:
    import pytest
    import uvicorn
    from sqlalchemy.engine import make_url
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.db import engine
    from tests import test_fire_camera_pairs as camera
    from tests.test_fire_continuity import alarms
    from tests.test_fire_late_comparison import late_pair
    from tests.test_setup_trial import _ok

    station, stream, pair = camera.station, camera.stream, camera.pair
    rapid_pair = camera.rapid_pair

    @pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated workbench and Chromium')
    @pytest.mark.parametrize('width', [1280, 390])
    def test_compare_join_reopen_and_restore(pair, station, monkeypatch, width):
        exercise(pair, station, monkeypatch, width)

    @pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated workbench and Chromium')
    @pytest.mark.parametrize('width', [390, 1280])
    def test_late_capture_keeps_first_intake(late_pair, station, monkeypatch, width):
        exercise(late_pair, station, monkeypatch, width, late=True)

    @pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated workbench and Chromium')
    @pytest.mark.parametrize('width', [390, 1280])
    def test_rapid_captures_stay_separate(rapid_pair, station, monkeypatch, width):
        pair,pins = rapid_pair
        exercise(pair, station, monkeypatch, width, pins=pins, rapid=True)

    def isolated():
        database = make_url(os.environ['GA_DATABASE_URL'])
        assert database.host == '127.0.0.1' and re.fullmatch('ga_test_[a-f0-9]{12}', database.database)

    @pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated workbench and Chromium')
    def test_duty_restores_a_group_after_camera_stops(pair, station, monkeypatch, client):
        exercise(pair, station, monkeypatch, 390, revoke=client)

    @pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated workbench and Chromium')
    @pytest.mark.parametrize('width', [1280, 390])
    def test_three_intakes_in_one_dialog(pair, station, stream, monkeypatch, width):
        wid,observe = stream
        frame = observe(70,box=(.18,.1,.29,.25))
        task = alarms(wid)[frame]
        assert task not in pair[3:5]
        exercise(pair,station,monkeypatch,width,unaffected={frame:task},triple=True)

    def exercise(pair, station, monkeypatch, width, pins=None, revoke=None, *, late=False, unaffected=None, triple=False, rapid=False):
        isolated()
        stopped = revoke is not None
        duty, _, base, older, newer, first, second = pair
        workspace = station[0]
        originals = []
        shots = [(older,first),(newer,second)]
        if triple:
            shots.extend((task,frame) for frame,task in unaffected.items())
        for task, frame in shots:
            response = duty.get(base+task+'/frames/'+frame)
            assert response.status_code == 200
            originals.append((frame, sha256(response.content).hexdigest()))
        assert originals[0][1] != originals[1][1]
        if pins:
            assert [digest for _, digest in originals] == pins
        if stopped:
            path = base+newer+'/camera-pairs/'+older
            view = _ok(duty.get(path))
            marked = _ok(duty.post(path, json=camera.command(view)))
            _ok(duty.post(path, json=camera.command(marked, 'join')))
            _ok(station[3]('stop'))
            # Stopping collection alone preserves existing task evidence.
            assert not _ok(duty.get(path))['items']
            assert duty.get(base+older+'/frames/'+first).status_code == 200
            grants = station[1]+'/observation-grants'
            row, = [r for r in _ok(revoke.get(grants))['grants'] if r['source'] == 'camera']
            data = {k:v for k,v in row.items() if k not in ('subject', 'available')}
            _ok(revoke.put(grants, json=dict(data, bound=False)))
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
            payload = [site, workspace, base, dict(duty.cookies), older, newer, originals, width,
                       bool(pins), stopped, late, list((unaffected or {}).values()), rapid]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__], input=json.dumps(payload),
                           text=True, check=True, timeout=100)
        finally:
            server.should_exit = True
            thread.join(5)
        assert not thread.is_alive()
        engine().dispose()
        assert alarms(workspace) == {**(unaffected or {}), first: older, second: newer}
        assert _ok(duty.get(station[1]+'/alerts'))['total'] == 2 + len(unaffected or {})
        for (task, _), (frame, digest) in zip(shots, originals, strict=True):
            detail = _ok(duty.get(base+task))
            assert detail['status'] == 'pending' and not detail.get('dispatch_group')
            response = duty.get(base+task+'/frames/'+frame)
            if stopped:
                assert response.status_code in (403, 404, 409)
            else:
                assert response.status_code == 200 and sha256(response.content).hexdigest() == digest


    @pytest.mark.skipif(not os.getenv('GA_DISPATCH_REPLAY') or os.getenv('GA_DISPATCH_DESK') != '1',
                        reason='Requires archived development stream, models and isolated browser')
    def test_changed_view_stays_separate_in_workbench(client, account, monkeypatch):
        """Keep uncertain views independent, including other intakes on the same camera."""
        from datetime import timedelta
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from generic_agents import industry_video_worker as worker
        from generic_agents.fire_media_clock import Capture
        from generic_agents.models import Audit
        from tests.test_fire_continuous_watch import start
        from tests.test_fire_parallel_review import fail
        from tests.test_industry_video import _station, process

        isolated()
        root = Path(os.environ['GA_WIRE_ORIGINAL'])/'pos04'/'relay'
        files = {x['jpeg']: int(x['index']) for x in json.loads((root/'frames.json').read_bytes())}
        archived = Path(os.environ['GA_DISPATCH_REPLAY']).read_bytes()
        assert sha256(archived).hexdigest() == 'c0baeb5272edb95b401ae13db93a49d8e7c624bfc4c4d8f000bfe9a1509dee0d'
        batches = json.loads(archived)['data']['pos04']['batches']
        t0 = batches[0]['frames'][0]['received']
        # The two historical reference frames remain in the open stream.
        # With location tracking, 7b8c5a3 already opens six independent tasks.
        assert [(files[f['digest']], f['received']-t0) for b in batches[:26] for f in b['frames']
                if files[f['digest']] in (72, 926)] == [(72, 0), (926, 34100)]
        for live in _station(client, account):
            wid, current, _ = start(client, live)
            seen = {}

            def replay(gateway, channel, deadline, permit, submit):
                stamp, started = permit.stamp(), time.monotonic()
                for step, source in enumerate(batches[:26], 1):
                    batch = Capture()
                    for frame in source['frames']:
                        raw = (root/f"{files[frame['digest']]:06d}.jpg").read_bytes()
                        assert sha256(raw).hexdigest() == frame['digest']
                        offset = frame['received']-t0
                        assert 0 <= offset < 40000
                        batch.append((stamp+timedelta(milliseconds=offset), raw))
                        batch.media.append((frame['pts'], frame['ordinal']))
                    time.sleep(max(0., started+offset/1000-time.monotonic()))
                    permit()
                    submit(batch)
                    with Session(engine()) as db:
                        events = list(db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.video.frame')
                            .where(Audit.data['segment_batch'].as_integer() == step)))
                    for event in events:
                        sample = next(f for f in source['frames'] if f['ordinal'] == event.data['media_clock']['ordinal'])
                        assert not event.data.get('view_changed')
                        seen[event.object_id] = (sample['digest'], bool(event.data.get('view_unverified')))
                        process(wid)

            monkeypatch.setattr(worker, 'read_segment', replay)
            monkeypatch.setattr(worker, '_blocked', fail)
            assert worker.watch_once(wid)
            with Session(engine()) as db:
                opened = list(db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.alert.created')
                                         .order_by(Audit.created_at)))
            receipts = {a.data['signal_id']: a.object_id for a in opened}
            assert len(opened) == len(set(receipts.values())) == len(seen) == 6
            assert set(receipts) == set(seen)
            assert [(files[seen[s][0]], seen[s][1]) for s in receipts] == [
                (72, False), (136, True), (248, False), (269, True), (884, False), (898, True)]
            assert [a.data.get('association') for a in opened] == [
                None, 'changed_view', 'separate', 'changed_view', 'separate', 'changed_view']
            first, second = opened[-2:]
            pins = [seen[a.data['signal_id']][0] for a in (first, second)]
            remaining = {a.data['signal_id']: a.object_id for a in opened[:-2]}
            base = live[1]+'/tasks/'
            older, newer = first.object_id, second.object_id
            duty = client if _ok(client.get(base+newer))['can_handle'] else current.staff
            calls = (duty, None, base, older, newer, first.data['signal_id'], second.data['signal_id'])
            for width in (1280, 390):
                exercise(calls, live, monkeypatch, width, pins, unaffected=remaining)
            with Session(engine()) as db:
                assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid).where(
                    Audit.action.in_(['industry.camera.compared', 'industry.fire.joined'])))
