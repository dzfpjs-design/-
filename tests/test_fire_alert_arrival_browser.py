"""Receive smoke alerts on a signed-in duty officer's live, idle page."""
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4


def observe():
    import re
    from playwright.sync_api import expect, sync_playwright
    url, user, password, directory, late, subjects = json.load(sys.stdin)
    folder = Path(directory)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=1280, height=840), locale='zh-CN')
        errors = []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert initial.value.json()['total'] == 0
        bell = page.locator('.ia-alert-toggle')
        expect(bell).to_have_attribute('aria-expanded','false')
        shown = []
        page.on('response',lambda r: shown.append(r.ok) if r.url.endswith('/alerts/shown') else None)
        (folder/'ready').touch()
        # Do not reload, click, focus, change filters or trigger a manual poll.
        card = page.locator('section.ia-inbox[aria-label="紧急告警"] button.ia-alert-item')
        if subjects:
            expect(bell).to_contain_text('待签收 '+str(len(subjects)), timeout=60000)
            expect(card).to_have_count(len(subjects))
            (folder/'visible').touch()
            assert all(sum(name in text for text in card.all_inner_texts()) == 1 for name in subjects)
            page.locator('.ia-inbox').screenshot(path=folder/'burst.png')
            card.filter(has_text=subjects[0]).click()
            page.get_by_role('button',name='签收任务',exact=True).click()
            expect(page.locator('.ia-ack-done').first).to_be_visible()
            page.reload()
            expect(bell).to_contain_text('待签收 '+str(len(subjects)-1))
            assert not errors
            browser.close()
            return
        title = '烟雾警报延迟' if late else '疑似烟雾'
        card.filter(has_text=title).wait_for(state='visible',timeout=105000 if late else 45000)
        (folder/'visible').touch()
        expect(bell).to_contain_text('待签收 1')
        expect(card).to_contain_text('待我签收')
        page.locator('.ia-inbox').screenshot(path=folder/'arrival.png')
        if os.getenv('GA_EXPECT_ALARM_PHOTO'):
            deadline = time.monotonic()+6
            while not shown and time.monotonic()<deadline:
                page.wait_for_timeout(100)
            assert shown==[True]
        card.click()
        if os.getenv('GA_EXPECT_ALARM_PHOTO'):
            image = page.locator('.ia-camera-frame .ia-thumb img').first
            expect(image).to_be_visible()
            blob = image.evaluate("""async img => {
                await img.decode();
                return Array.from(new Uint8Array(await (await fetch(img.src)).arrayBuffer()));
            }""")
            assert sha256(bytes(blob)).hexdigest()==os.environ['GA_EXPECT_ALARM_PHOTO']
            page.locator('.ia-camera-frame').first.screenshot(path=folder/'opening.png')
        if late:
            frame = page.locator('.ia-camera-frame').filter(has_text='延迟报警 · 历史画面')
            expect(frame).to_be_visible()
            for label, key in (('拍摄', 'captured'), ('接收', 'received')):
                expect(frame).to_contain_text(label)
                expect(frame).to_contain_text(late[key])
            # The user must be able to see the actual original, not a placeholder.
            thumb = frame.locator('.ia-thumb img')
            expect(thumb).to_be_visible()
            blob = thumb.evaluate("""async img => {
                await img.decode();
                const response = await fetch(img.src);
                return Array.from(new Uint8Array(await response.arrayBuffer()));
            }""")
            assert sha256(bytes(blob)).hexdigest() == late['sha']
            frame.screenshot(path=folder/'history.png')
        page.get_by_role('button',name='签收任务',exact=True).click()
        expect(page.locator('.ia-ack-done').first).to_be_visible()
        page.reload()
        expect(bell).to_contain_text('告警提醒')
        signed = page.locator('.ia-ack-done').first
        entry = page.locator('button.ia-row').filter(has_text=title)
        signed.or_(entry).first.wait_for(state='visible')
        if not signed.is_visible():
            entry.click()
        expect(signed).to_be_visible()
        signed.screenshot(path=folder/'reloaded.png')
        if os.getenv('GA_EXPECT_ALARM_PHOTO'):
            trail = page.locator('.ia-incident-trail')
            trail.locator('summary').click()
            expect(trail.locator('span')).to_have_text(['警报登记','值班页面首次显示',re.compile('接警签收.*')])
            trail.screenshot(path=folder/'timeline.png')
        assert not errors
        browser.close()


if __name__ == '__main__':
    observe()
else:
    import pytest
    import uvicorn
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.fire_media_clock import Capture
    from generic_agents.industry_automation import IndustryAlarm
    from generic_agents.industry_preview import load_app
    from generic_agents.industry_tasks import _responsible, IndustryTask
    from generic_agents.models import now, User
    from generic_agents.security import Principal, password_hash
    from tests.test_fire_continuous_watch import start
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @contextmanager
    def _duty_browser(client,account,station,monkeypatch,tmp_path,*,late=None,subjects=None,viewer=__file__):
        wid, _, current, _, _ = station
        identity = station[1].split('/')[-1]
        owner = _ok(client.get('/api/me'))['user_id']
        user, password = account[:2]
        with Session(engine()) as db, db.begin():
            setup = load_app(db,Principal(owner,wid,'admin',''),identity)
            smoke, = [b for b in setup['businesses'] if b.get('sheet',{}).get('code')=='smoke']
            actor = _responsible(setup,smoke['steps'][0])['user_id']
            if actor != owner:
                # Only the isolated operator created by _station has no reusable login.
                assert actor == _ok(current.staff.get('/api/me'))['user_id']
                user, password = db.get(User,actor).username, str(uuid4())
                db.get(User,actor).password_hash = password_hash(password)

        server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning',
                                               lifespan='off',access_log=False))
        thread = threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(),'allowed_origins',site)
            url = f'{site}/setup/?view=industry&instance={identity}&workspace={wid}'
            with subprocess.Popen([os.environ['GA_PLAYWRIGHT_PYTHON'],viewer],stdin=subprocess.PIPE,text=True) as proc:
                try:
                    proc.stdin.write(json.dumps([url,user,password,str(tmp_path),late,subjects]))
                    proc.stdin.close()
                    end = time.monotonic()+35
                    while not (tmp_path/'ready').exists():
                        assert proc.poll() is None and time.monotonic()<end
                        time.sleep(.05)
                    yield actor, proc
                    assert proc.wait(timeout=35)==0
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            server.should_exit=True
            thread.join(5)

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_TEMPORAL','GA_PLAYWRIGHT_PYTHON')),
                        reason='Requires pinned public video frames, smoke runtime and browser')
    @pytest.mark.parametrize('name,ledger,period,groups,trigger,recovered,damage',[
        ('pos13','ff9cfc4e2ef9789066b2cce03c50e530500b77dc09e4d3d3b4a9f750cd946d8e',
         '100/2997', ((2,), (10,)), 2, 3, False),
        ('pos13','ff9cfc4e2ef9789066b2cce03c50e530500b77dc09e4d3d3b4a9f750cd946d8e',
         '100/2997', ((2,), (10,)), 2, 3, True),
        ('pos07','08be03a2c35ec389e80e19a2df9ae3d4671c40d290484a38421ef2effa6c386c',
         '1/10', ((420,423,426,429,432), (435,438,441,444,447)), 447, 446, False),
        # A deliberately longer 500 ms sample gap. The last three skipped
        # pictures do not include the genuine first successor, frame 446.
        ('pos07','08be03a2c35ec389e80e19a2df9ae3d4671c40d290484a38421ef2effa6c386c',
         '1/10', ((433,436,439,442,445), (450,)), 445, 446, False),
        # First lookback is a genuine short peak. Lose the next inference
        # after this peak is already confirmed by the local detector.
        ('pos03','7543fe7e956e999911c4b684a376f0009caad634c52f71a0b625df542cdb1e6f',
         '66667/1000000', ((156,), (159,)), 159, 157, 'timeout'),
    ],ids=['opening','interrupted','previous','later','later-timeout'])
    def test_camera_opening_straddles_batches(client,account,monkeypatch,tmp_path,
                                             name,ledger,period,groups,trigger,recovered,damage):
        """Replay pinned short peaks with a controlled sample phase and real inference."""
        from fractions import Fraction
        from generic_agents.evidence import evidence_bytes
        from generic_agents.industry_camera_reports import _ACTION
        from generic_agents.models import Audit, Observation
        from scripts.fire_alert_video import checked

        folder = Path(os.environ['GA_FIRE_TEMPORAL'])/'网关逐帧复核'/name/'relay'
        rows = json.loads(checked(folder/'result.json', ledger))['rows']
        first = groups[0][0]
        frames = {i:checked(folder/f'{i:06d}.jpg',rows[i]['jpeg']) for i in range(first,groups[-1][-1]+1)}
        minimum = .35 if damage == 'timeout' else .40
        assert minimum <= rows[trigger]['primary'] < .50 <= rows[recovered]['primary']
        assert all(rows[i]['primary'] < .5 for group in groups for i in group)
        monkeypatch.setenv('GA_EXPECT_ALARM_PHOTO', rows[recovered]['jpeg'])
        monkeypatch.setattr(settings(),'video_watch_adjacent',True)
        monkeypatch.setattr(settings(),'video_watch_interval_review',True)
        for station in _station(client,account):
            wid,current,_ = start(client,station)
            if damage == 'timeout':
                original_infer = worker.infer
                pairs = []
                def infer(batch, context, pins, validate):
                    if context.get('_check_pairs'):
                        pairs.append(batch[0][1])
                        if len(pairs) == 2:
                            raise TimeoutError('optional detector')
                    return original_infer(batch, context, pins, validate)
                monkeypatch.setattr(worker, 'infer', infer)
            elif damage:
                from generic_agents import evidence
                original = evidence.save_evidence
                attempts = []

                def fault(db, p, content, *args, **kwargs):
                    photo = original(db,p,content,*args,**kwargs)
                    if content == frames[recovered]:
                        attempts.append(photo.id)
                        if len(attempts) == 1:
                            # Only in the isolated test store; an interrupted
                            # flush leaves a partial blob but no committed row.
                            (settings().storage_dir/photo.storage_key).write_bytes(content[:25])
                            raise TimeoutError('interrupted alarm image')
                    return photo
                monkeypatch.setattr(evidence,'save_evidence',fault)

            def replay(gateway,channel,deadline,validate,submit):
                began = now()

                def sample(i):
                    pts = round(Fraction(period)*1_000_000*(rows[i]['pts']-rows[first]['pts']))
                    return began+timedelta(microseconds=pts),frames[i],pts,i-first+1

                previous = None
                for group in groups:
                    batch = Capture()
                    for i in group:
                        stamp,raw,pts,ordinal = sample(i)
                        batch.append((stamp,raw))
                        batch.media.append((pts,ordinal))
                        if previous is not None:
                            skipped = list(range(previous+1,i))
                            batch.interval[ordinal] = [sample(j) for j in sorted(set(skipped[:1]+skipped[-3:]))]
                            batch.adjacent[ordinal] = sample(i-1)
                        previous = i
                    time.sleep(max(0,(stamp-now()).total_seconds()))
                    validate()
                    submit(batch)

            monkeypatch.setattr(worker,'read_segment',replay)
            with _duty_browser(client,account,station,monkeypatch,tmp_path) as (actor,proc):
                assert worker.watch_once(wid) and not current()['issue']
                assert current()['latest'].get('signal') and current()['latest']['alarm']
                # A weak first sample may queue its own observation before the alarm.
                for _ in range(2):
                    process(wid)
                    with Session(engine()) as db:
                        if db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid)):
                            break
                else:
                    pytest.fail('No alarm for the recovered frame')
            engine().dispose()
            with Session(engine()) as db:
                if damage == 'timeout':
                    assert pairs == [frames[157], frames[158]]
                elif damage:
                    from generic_agents.models import Evidence
                    assert len(attempts)==2 and db.get(Evidence,attempts[0]) is None
                    assert db.get(Evidence,attempts[1]).sha256 == rows[recovered]['jpeg']
                event, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
                task = db.get(IndustryTask,event.task_id)
                assert task.status=='in_progress' and task.accepted_by==actor
                records = {r.action:r.data for r in db.scalars(select(Audit).filter_by(
                    workspace_id=wid,object_id=event.signal_id))}
                photo,meta = records[_ACTION],records['industry.video.frame']
                hint = meta['adjacent']
                if trigger>first and recovered>trigger:
                    # The pair alone cannot certify the view after a batch cut.
                    assert 'alarm_areas' not in meta and 'review_cue' not in meta
                expected = 'end' if damage == 'timeout' else 'start' if recovered>trigger else None
                assert hint.get('side') == expected
                assert hint['trigger_ordinal']==trigger-first+1
                assert hint['trigger_sha']==rows[trigger]['jpeg'] and meta['media_clock']['ordinal']==recovered-first+1
                assert abs(hint['trigger_probability']-rows[trigger]['primary']) < .0001
                observed = db.get(Observation,event.signal_id)
                assert abs(observed.data['attributes']['smoke_probability']-rows[recovered]['primary']) < .0001
                _,raw = evidence_bytes(db, Principal(actor,wid,'operator',''), photo['image'])
                assert raw==frames[recovered] and photo['sha']==rows[recovered]['jpeg']
                receipt, = db.scalars(select(Audit).filter_by(workspace_id=wid,object_id=task.id,
                    action='industry.alert.shown'))
                assert receipt.data['viewer']=='assigned' and receipt.created_at<=task.accepted_at

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_BACKDROP_ROOT','GA_PLAYWRIGHT_PYTHON')),
                        reason='Requires private vehicle footage, local vision runtime and browser')
    def test_observed_alert_and_persisted_acceptance(client,account,monkeypatch,tmp_path):
        decoded = subprocess.check_output([os.environ['GA_SMOKE_PYTHON'],
            str(Path(__file__).with_name('test_fire_backdrop_browser.py')),str(tmp_path)],text=True,timeout=40)
        frames = json.loads(decoded)[:10]
        assert frames[7]==[21,2.1] and frames[-1]==[27,2.7]
        for station in _station(client,account):
            wid,current,_ = start(client,station)
            timing, real_infer = {}, worker.infer
            def timed(batch,*args,**kwargs):
                before = time.monotonic()
                rows = real_infer(batch,*args,**kwargs)
                after = time.monotonic()
                if any(r['alarm'] for r in rows):
                    assert batch.media[2]==(2100000,22) and [r['alarm'] for r in rows[:3]]==[False,False,True]
                    timing.update(submit=before, inferred=after)
                return rows

            def replay(gateway,channel,deadline,validate,submit):
                began, timing['start'] = now(), time.monotonic()
                for offset in (0,5):
                    batch = Capture()
                    for i,t in frames[offset:offset+5]:
                        batch.append((began+timedelta(seconds=t),(tmp_path/f'{i}.jpg').read_bytes()))
                        batch.media.append((round(t*1e6),i+1))
                    time.sleep(max(0,(batch[-1][0]-now()).total_seconds()))
                    validate()
                    submit(batch)
                    if current()['latest'].get('signal'):
                        process(wid)
                        timing['processed'] = time.monotonic()

            monkeypatch.setattr(worker,'infer',timed)
            monkeypatch.setattr(worker,'read_segment',replay)
            with _duty_browser(client,account,station,monkeypatch,tmp_path) as (actor, proc):
                assert worker.watch_once(wid) and not current()['issue']
                # Read every timestamp on the server. Older macOS Python
                # versions give each process a different monotonic epoch.
                while not (tmp_path/'visible').exists():
                    assert proc.poll() is None and time.monotonic()-timing['submit']<=31
                    time.sleep(.01)
                timing['visible'] = time.monotonic()
            elapsed = {k:round(t-timing['start'],4) for k,t in timing.items()}
            (tmp_path/'timing.json').write_text(json.dumps(elapsed))
            assert timing['submit'] < timing['inferred'] < timing['processed']
            assert 0 < timing['visible']-timing['submit'] <= 30
            assert 0 < timing['visible']-timing['inferred'] < 8
            engine().dispose()
            with Session(engine()) as db:
                event, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
                task = db.get(IndustryTask,event.task_id)
                assert event.signal_id == current()['latest']['signal']
                assert task.status=='in_progress' and task.accepted_by==actor and task.accepted_at

    @pytest.mark.skipif(os.getenv('GA_FIRE_DELAY_BROWSER') != '1' or not os.getenv('GA_PLAYWRIGHT_PYTHON'),
                        reason='Opt in to a real one-minute queue delay and browser')
    def test_gateway_alarm_after_queue_delay(client,account,monkeypatch,tmp_path):
        from zoneinfo import ZoneInfo
        from generic_agents.fire_notice import pending_job
        from generic_agents.industry_worker import cycle
        from generic_agents.models import Observation
        from tests.test_fire_obscured_evidence import picture

        local = ZoneInfo('Asia/Shanghai')
        for station in _station(client,account):
            wid, url, _, change, _ = station
            _ok(change('stop'))
            endpoint = url+'/observation-grants'
            options = _ok(client.get(endpoint))
            camera, = [g for g in options['grants'] if g['source']=='camera' and g['bound']]
            identity = {k:camera[k] for k in ('entity_id','source_id','extractor_id')}
            identity['release_id'] = options['release_id']
            binding = {k:camera[k] for k in ('source','metric','threshold','version','bound','camera_view')}
            enabled = _ok(client.put(endpoint,json=dict(**identity,**binding,max_age_seconds=60)))
            assert enabled['available'] and enabled['max_age_seconds']==60

            # Distinguish the capture second from server reception without shifting any clock.
            captured = now().astimezone(local)
            original = picture(133)
            image = _ok(client.post('/api/evidence',content=original,headers={'content-type':'image/jpeg'}))
            time.sleep(2)
            report = dict(**identity,observed_at=captured.isoformat(),startup_mode='automatic',
                          smoke_probability=.86,evidence_id=image['id'],sha256=image['sha256'],
                          request_id=str(uuid4()))
            signal = _ok(client.post(url+'/camera-reports',json=report))['id']
            with Session(engine()) as db:
                obs = db.get(Observation,signal)
                assert obs.workspace_id==wid and obs.observed_at==captured
                received = obs.created_at.astimezone(local)
                assert 2 <= (received-captured).total_seconds() < 60
            late = dict(captured=captured.strftime('%H:%M:%S'),received=received.strftime('%H:%M:%S'),
                        sha=sha256(original).hexdigest())
            queued = pending_job(wid)
            assert queued
            with _duty_browser(client,account,station,monkeypatch,tmp_path,late=late) as (actor, proc):
                time.sleep(61)
                assert proc.poll() is None and not (tmp_path/'visible').exists()
                assert pending_job(wid)==queued
                assert cycle(wid,once=True)
            assert not pending_job(wid)
            engine().dispose()
            with Session(engine()) as db:
                event, = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
                assert event.signal_id==signal
                task = db.get(IndustryTask,event.task_id)
                assert task.status=='in_progress' and task.accepted_by==actor and task.accepted_at
                assert (task.created_at-received).total_seconds() >= 60
            evidence = _ok(client.get(url+'/tasks/'+event.task_id))['incident_evidence']
            assert not evidence['items'] and [item['frame'] for item in evidence['late_frames']]==[signal]
