"""Real queue selection, with a controlled capture boundary and isolated PostgreSQL."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import now, VideoReadReservation
from tests.test_fire_watch_parallel import pair
from tests.test_industry_video import station
from tests.test_industry_observation import _ingest
from tests.test_setup_trial import _ok


def by_channel(pair, channel):
    return next(x for x in pair.rows() if x['channel_id'] == channel)


def watch(db, pair, channel):
    return db.scalar(select(Watch).filter_by(workspace_id=pair.workspace, channel_id=channel))


def overdue(pair, channel):
    with Session(engine()) as db, db.begin():
        row = watch(db, pair, channel)
        row.due = now()-timedelta(minutes=3)
        return row.id


def test_recheck_goes_ahead_of_backlog_without_starving_it(client, pair):
    old = overdue(pair, pair.north)
    _ok(pair.command(by_channel(pair,pair.south),'check'))
    engine().dispose()
    assert worker.watch_once(pair.workspace)
    assert by_channel(pair,pair.south)['latest']['alarm']
    assert not by_channel(pair,pair.north)['latest']
    with Session(engine()) as db, db.begin():
        assert db.scalar(select(VideoReadReservation.channel_id).filter_by(workspace_id=pair.workspace)) == pair.south
        # Model a second authorized request ten seconds later while still backlogged.
        row = watch(db,pair,pair.south)
        row.data = {**row.data,'checked':(now()-timedelta(seconds=15)).isoformat()}
    _ok(pair.command(by_channel(pair,pair.south),'check'))
    engine().dispose()
    assert worker._claim(pair.workspace)[1] == old
    assert worker._claim(pair.workspace)[1] != old
    assert not worker._claim(pair.workspace)


def alert(client, station):
    wid, url, _, _, sensor = station
    _ingest(client,sensor,{'smoke_concentration':87})
    process_workspace(wid)
    task, = _ok(client.get(url+'/tasks'))['items']
    path = url+'/tasks/'+task['id']
    _ok(client.post(path+'/place', json=dict(version=_ok(client.get(path))['version'],revision=0,
        request_id=str(uuid4()),latitude=24.009,longitude=117.,reason='巡护点定位')))
    return task['id']


def test_located_urgent_supplement_before_overdue_unrelated_camera(client, pair, station):
    task = alert(client,station)
    overdue(pair,pair.south)
    with Session(engine()) as db, db.begin():
        watch(db,pair,pair.north).due = now()+timedelta(seconds=10)
    assert worker.watch_once(pair.workspace)
    engine().dispose()
    assert by_channel(pair,pair.north)['supplement']['task_id'] == task
    assert not by_channel(pair,pair.south)['latest']
    assert worker.watch_once(pair.workspace)
    assert by_channel(pair,pair.south)['latest']['alarm']


def test_idle_threads_sleep_but_urgent_views_are_still_found(client,pair,station):
    with Session(engine()) as db, db.begin():
        for channel in (pair.north,pair.south):
            row = watch(db,pair,channel)
            row.due = now()+timedelta(seconds=120)
            if channel==pair.south:
                row.data = {**row.data,'issue':'等待读取间隔或可用次数'}
    assert not worker.kick(pair.workspace)
    task = alert(client,station)
    threads = worker.kick(pair.workspace,once=True)
    for thread in threads:
        thread.join(12)
    assert len(threads)==1 and not threads[0].is_alive()
    assert by_channel(pair,pair.north)['supplement']['task_id']==task
    assert not by_channel(pair,pair.south)['latest']


def test_supplement_cannot_jump_a_budget_retry_or_disabled_watch(client,pair,station):
    alert(client,station)
    south = overdue(pair,pair.south)
    with Session(engine()) as db, db.begin():
        row = watch(db,pair,pair.north)
        row.data = {**row.data,'issue':'等待读取间隔或可用次数'}
        row.due = now()+timedelta(seconds=90)
    assert worker._claim(pair.workspace)[1] == south
    assert not worker._claim(pair.workspace)
    _ok(pair.command(by_channel(pair,pair.north),'stop'))
    assert not worker._claim(pair.workspace)


def test_locked_recheck_does_not_prevent_other_claims(client,pair):
    south = overdue(pair,pair.south)
    _ok(pair.command(by_channel(pair,pair.north),'check'))
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch).filter_by(
            workspace_id=pair.workspace,channel_id=pair.north).with_for_update())
        assert row.data['requested']
        assert worker._claim(pair.workspace)[1] == south
        assert not worker._claim(pair.workspace)
    assert worker._claim(pair.workspace)[1] != south
    assert not worker._claim(pair.workspace)

def test_fleet_backlog_preserves_both_priorities_and_drains_once(client, pair, station):
    """295 scheduling rows. Only the two authorized test bindings may capture."""
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic
    from generic_agents.contracts import digest
    from generic_agents.industry_observation import IndustryObservationGrant as Grant
    from generic_agents.models import Capability, MediaChannel
    task_id = alert(client, station)
    _ok(pair.command(by_channel(pair,pair.south),'check'))
    workspace = pair.workspace
    with Session(engine()) as db, db.begin():
        other = watch(db, pair, pair.south)
        source = db.get(Grant,other.grant_id)
        channel = db.get(MediaChannel,other.channel_id)
        origin = db.get(Capability,source.source_id)
        # Queue-only records. No active endpoints, credentials or usage grants.
        def copy(record, **changes):
            values = {c.name:getattr(record,c.name) for c in record.__table__.columns
                      if c.name not in ('id','created_at') and not c.info.get('typed_payload_internal')}
            return type(record)(**{**values, **changes, 'id':str(uuid4())})
        cameras, devices, grants, due = [], [], [], []
        for i in range(293):
            value = {**origin.data,'name':f'queue{i}'}
            cameras.append(copy(origin,name=value['name'],status='draft',validated_hash=None,
                                data=value,content_hash=digest(value)))
            devices.append(copy(channel,path=f'queue{i}',data={'read_authorized':False}))
            grants.append(copy(source,source_id=cameras[-1].id,bound=False))
            due.append(copy(other,grant_id=grants[-1].id,channel_id=devices[-1].id,
                data={'requested':False}, due=other.due-timedelta(seconds=300-i)))
        for rows in (cameras,devices,grants,due):
            db.add_all(rows)
            db.flush()
        ordinary = [v.id for v in due]
        north = watch(db,pair,pair.north)
        north.due = other.due + timedelta(seconds=15)
        north_id, south_id = north.id, other.id
    engine().dispose()
    start = monotonic()
    assert worker._claim(workspace)[1] == south_id
    next_claim = worker._claim(workspace)
    assert next_claim[1] == north_id and next_claim[3]['task_id']==task_id
    assert worker._claim(workspace)[1] == ordinary[0]
    urgent_time = monotonic()-start

    def drain():
        ids = []
        while result := worker._claim(workspace):
            ids.append(result[1])
            assert len(ids) < len(ordinary)
        return ids
    with ThreadPoolExecutor(max_workers=4) as pool:
        queues = [pool.submit(drain) for _ in range(4)]
        remaining = [v for job in queues for v in job.result(timeout=40)]
    assert sorted(remaining) == sorted(ordinary[1:])
    with Session(engine()) as db:
        assert not db.scalar(select(VideoReadReservation.id).filter_by(workspace_id=workspace))
    print('claim-only; first three, all 295 (s)',round(urgent_time,3),round(monotonic()-start,3))
