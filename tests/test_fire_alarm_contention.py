"""An accepted camera alarm must not sleep through a burst of authorization checks."""
from concurrent.futures import ThreadPoolExecutor
import time

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from generic_agents import industry_worker as alerts, industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.models import DomainInstance
from generic_agents.worker import process_once
from tests.test_industry_video import station
from tests.test_setup_trial import _ok


def test_alarm_joins_two_overlapping_permits_and_publishes_in_same_pass(client, station):
    wid, url, current, _, _ = station
    app = url.rsplit('/', 1)[1]
    assert video.watch_once(wid)
    signal = current()['frame']['signal']
    assert process_once(workspace_id=wid, kinds=['process_observation'], deliver=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine()) as a, a.begin(), Session(engine()) as b, b.begin():
            for reader in (a, b):
                assert reader.get(DomainInstance, app, with_for_update={'read': True})
            owners = dict(a=a.scalar(select(func.pg_backend_pid())),
                          b=b.scalar(select(func.pg_backend_pid())))
            work = pool.submit(alerts.process_workspace, wid)
            # Release only once PostgreSQL sees the scheduler queued behind
            # these readers. A skip-only implementation would finish early.
            waiting = text("""
                SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted
                    AND pg_blocking_pids(pid) && ARRAY[CAST(:a AS integer), CAST(:b AS integer)])
            """)
            deadline = time.monotonic() + 2
            while not a.scalar(waiting, owners):
                assert not work.done() and time.monotonic() < deadline
                time.sleep(.002)
        assert work.result(timeout=5) == 1
    engine().dispose()
    assert _ok(client.get(url + '/alerts'))['total'] == 1
    with Session(engine()) as db:
        assert db.scalars(select(IndustryAlarm.signal_id).filter_by(workspace_id=wid)).all() == [signal]


def test_camera_wait_preserves_tighter_limits_and_restores_transaction(station):
    _, url, _, _, _ = station
    app = url.rsplit('/', 1)[1]
    query = select(DomainInstance).where(DomainInstance.id == app)
    with Session(engine()) as db, db.begin():
        db.execute(text("SET LOCAL lock_timeout = '8ms'"))
        db.execute(text("SET LOCAL statement_timeout = '3s'"))
        with Session(engine()) as reader, reader.begin():
            reader.get(DomainInstance, app, with_for_update={'read': True})
            assert alerts._CameraWait().acquire(db, query) is None
            assert db.scalar(text('SHOW lock_timeout')) == '8ms'
            assert db.scalar(text('SHOW statement_timeout')) == '3s'
        effective = select(func.current_setting('lock_timeout')).select_from(DomainInstance).where(
            DomainInstance.id == app)
        wait = alerts._CameraWait()
        assert wait.acquire(db, effective) == '8ms'
        assert db.scalar(text('SHOW statement_timeout')) == '3s'
        # Later apps share the same deadline, even after a successful wait.
        wait.deadline = time.monotonic() - 1
        assert wait.acquire(db, query) is None


def test_busy_smoke_application_retries_after_commit(client,station,monkeypatch):
    wid,url,current,_,_ = station
    assert video.watch_once(wid)
    signal = current()['frame']['signal']
    assert process_once(workspace_id=wid,kinds=['process_observation'],deliver=False)
    monkeypatch.setattr(video,'kick',lambda *a,**kw:())
    with Session(engine()) as db, db.begin():
        # Another camera is still checking the same application. The worker
        # must not create a task until it can recheck the current release.
        db.get(DomainInstance,url.rsplit('/',1)[1],with_for_update=True)
        started = time.monotonic()
        busy = alerts.cycle(wid)
        duration = time.monotonic()-started
        assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
    print('busy while smoke application locked',busy,'scheduler tick',round(duration,3))
    assert duration < 2
    assert busy
    assert alerts.cycle(wid)
    engine().dispose()
    assert _ok(client.get(url+'/alerts'))['total']==1
    with Session(engine()) as db:
        assert db.scalars(select(IndustryAlarm.signal_id).filter_by(workspace_id=wid)).all()==[signal]


def test_poll_hint_cannot_survive_withdrawal_of_camera_grant(client,station,monkeypatch):
    wid,url,current,_,_ = station
    assert video.watch_once(wid)
    assert process_once(workspace_id=wid,kinds=['process_observation'],deliver=False)
    grant_id = current()['grant_id']
    app = url.rsplit('/',1)[1]
    monkeypatch.setattr(video,'kick',lambda *a,**kw:())
    with Session(engine()) as db, db.begin():
        db.get(DomainInstance,app,with_for_update=True)
        db.get(IndustryObservationGrant,grant_id).bound = False
        db.flush()
        assert alerts.cycle(wid)
    with Session(engine()) as db, db.begin():
        db.get(DomainInstance,app,with_for_update=True)
        assert not alerts.cycle(wid)
    assert not alerts.cycle(wid)
    assert _ok(client.get(url+'/alerts'))['total']==0
    with Session(engine()) as db:
        assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
