"""The camera authorization owns the temporary reference. Alerts remain independent."""
from types import SimpleNamespace
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_area_guard as guard, industry_video as video
from generic_agents.fire_review import FireFrame
from generic_agents.models import Audit, now
from tests.test_fire_continuous_watch import picture, start
from tests.test_industry_video import engine, station, worker, process
from tests.test_setup_trial import _ok

# Deliberately synthetic, used only to exercise record ownership and failures.
ORIGIN = dict(shape=[240,320], locked='grid', common=[True]*60)


def signal():
    return dict(view_stable=True, alarm=True, smoke_probability=.88, secondary_score=.74,
                visibility='detail',category='broad',follow_up=True,reason='疑似烟雾')


def test_legacy_cannot_keep_features_and_never_loses_an_alarm():
    row = SimpleNamespace(data={})
    moved = dict(signal(),view_changed=True)
    moved.pop('view_stable')
    guard.persist(None,row,[moved],{'area':{'origin':ORIGIN},'area_checked':True})
    assert guard.read(None,row) is None and guard.status(row.data)=='reset'
    assert set(row.data)=={'area_hold'}
    for next_frame in (signal(),{'alarm':True},{'alarm':True,'view_check':'checking'}):
        guard.persist(None,row,[next_frame],None)
        assert next_frame['alarm'] and next_frame['view_changed'] and 'view_stable' not in next_frame


def test_untimed_start_cannot_establish_the_reference():
    from generic_agents.fire_media_clock import Capture, Timeline, UNKNOWN
    timeline, batch, window = Timeline(), Capture(), dict(area={})
    stamp = now()
    for i in range(4):
        batch.append((stamp+timedelta(seconds=.25*i),bytes([i])))
        batch.media.append((UNKNOWN,i+1))
    timeline.before(batch,window)
    window['area'] = {'origin':ORIGIN}
    results = [signal() for _ in batch]
    timeline.after(batch,results,window)
    assert window['area']=={}
    assert all(r['alarm'] and not r.get('view_stable') and r['view_check']=='unconfirmed' for r in results)


def test_corrupt_binding_and_rollback_never_reuse_another_camera(client,station):
    wid, current, change = start(client,station)
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        guard.persist(db,row,[signal()],dict(area_checked=True,area={'origin':ORIGIN}))
        assert guard.read(db,row)['origin']==ORIGIN
        for field in ('activation','proof','automation','models','grant','monitoring_consent'):
            altered = SimpleNamespace(**row.__dict__)
            altered.data = dict(row.data,**{field:'different'})
            assert guard.read(db,altered)=={'reset':True}
        for field in ('workspace_id','id','actor_id','channel_id','grant_id'):
            altered = SimpleNamespace(**row.__dict__)
            setattr(altered,field,'00000000-0000-0000-0000-000000000001')
            assert guard.read(db,altered)=={'reset':True}
        row.data = dict(row.data, area_hold='pending')
        row.data.pop('area_key')
        assert guard.read(db,row)=={'reset':True}
    engine().dispose()
    assert current()['area_check']=='reset'
    _ok(change('stop'))
    with Session(engine()) as db:
        assert not db.scalar(select(video.IndustryVideoOrigin.id).filter_by(workspace_id=wid))


def test_withdraw_observation_grant_removes_reference_and_rejects_reuse(client, station):
    from generic_agents.industry_observation import IndustryObservationGrant

    wid,current,change = start(client,station)
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        grant = db.get(IndustryObservationGrant,row.grant_id)
        command = dict(entity_id=grant.entity_id,source_id=grant.source_id,extractor_id=grant.extractor_id,
                       release_id=grant.release_id,version=grant.version,source='camera',bound=False,
                       metric='smoke_probability',threshold=grant.data['threshold'],
                       max_age_seconds=grant.data['max_age_seconds'])
        guard.persist(db,row,[signal()],dict(area_checked=True,area={'origin':ORIGIN}))
        assert guard.read(db,row)['origin']==ORIGIN
    endpoint = station[1]+'/observation-grants'
    assert client.put(endpoint,json=dict(command,version=command['version']+1)).status_code==409
    with Session(engine()) as db:
        assert db.scalar(select(video.IndustryVideoOrigin.id).filter_by(workspace_id=wid))
    _ok(client.put(endpoint,json=command))
    engine().dispose()
    assert not current()['current']
    with Session(engine()) as db:
        assert not db.scalar(select(video.IndustryVideoOrigin.id).filter_by(workspace_id=wid))
        assert 'area_key' not in db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid)).data
    _ok(change('stop'))


@pytest.mark.parametrize('failure',['missing','damaged','write','clock','unsupported','activation'])
def test_reference_failure_retains_real_alarm_without_proving_location(
        client,station,monkeypatch,failure):
    wid,current,change = start(client,station)
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))
        if failure!='write':
            guard.persist(db,row,[signal()],dict(area_checked=True,area={'origin':ORIGIN}))
            item = db.scalar(select(video.IndustryVideoOrigin).filter_by(workspace_id=wid))
            if failure=='missing':
                db.delete(item)
            elif failure=='damaged':
                item.data = dict(item.data,locked='other')
            elif failure=='activation':
                row.data = {k:v for k,v in row.data.items() if k!='activation'}
        else:
            # A conflict during the nested write must not abort the alert.
            db.add(video.IndustryVideoOrigin(workspace_id=wid,watch_id=row.id,data=ORIGIN))

    def infer(batch,context,*a):
        segment = context['_segment']
        if failure!='unsupported':
            segment['area_checked'] = True
            if failure=='write':
                segment['area'] = {'origin':ORIGIN}
        return [signal() for _ in batch]

    def read(gw,ch,deadline,validate,submit):
        from generic_agents.fire_media_clock import Capture, UNKNOWN
        batch = Capture()
        batch.extend(picture('orange'))
        batch.media = [(UNKNOWN if failure=='clock' else 500000,1)]
        validate()
        submit(batch)

    monkeypatch.setattr(worker,'infer',infer)
    monkeypatch.setattr(worker,'read_segment',read)
    engine().dispose()
    assert worker.watch_once(wid)
    record = current()
    assert not record['issue'] and record['latest']['alarm'] and record['latest']['last_view_changed']
    assert record['area_check']==('reconnecting' if failure in ('clock','unsupported') else 'reset')
    frame = record['frame']['signal']
    process(wid)
    with Session(engine()) as db:
        audit = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=frame,action='industry.video.frame'))
        assert audit.data['view_changed'] and 'origin' not in audit.data
        assert not db.scalar(select(FireFrame.id).filter_by(workspace_id=wid,signal=frame))
    assert 'area_key' not in record and 'area_hold' not in record and 'origin' not in record
    _ok(change('stop'))
    assert current()['area_check'] is None
