"""Task-scoped supplemental views, through real grants, worker claims and evidence APIs."""
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import now
from tests.test_fire_obscured_evidence import locate, picture, quiet
from tests.test_industry_observation import _ingest
from tests.test_industry_video import station, process, worker, engine, process_workspace
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


def opening(client, station, raw=None, score=.92):
    wid, url, current, _, sensor = station
    source = publish(client,manifest('source',name='ridge_camera',allowed_agent_roles=['perception'],
        description='东坡摄像头',execution={'adapter':'upload'},
        specification={'source_type':'camera','timezone':'UTC'}))
    with Session(engine()) as db:
        grant = db.get(IndustryObservationGrant,current()['grant_id'])
        release = grant.release_id
        other = {**sensor,'source_id':source['id'],'extractor_id':grant.extractor_id,
                 'source':'camera','metric':'smoke_probability','threshold':.5}
    _ok(client.put(url+'/observation-grants',json=other))
    raw = raw or picture(70)
    photo = _ok(client.post('/api/evidence',content=raw,headers={'content-type':'image/jpeg'}))
    body = {k:other[k] for k in ('source_id','entity_id','extractor_id')}
    body['release_id'] = release
    _ok(client.post(url+'/camera-reports',json=dict(**body,request_id=str(uuid4()),startup_mode='automatic',
        observed_at=now().isoformat(),smoke_probability=score,
        evidence_id=photo['id'],sha256=photo['sha256'])))
    process(wid)
    task, = _ok(client.get(url+'/tasks'))['items']
    path = url+'/tasks/'+task['id']
    locate(client,path)
    return path


def retry(wid):
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert not watch.data.get('covered')
        key, = watch.data['supplement_wait']
        watch.data = dict(watch.data,supplement_wait={key:(now()-timedelta(seconds=1)).isoformat()})
    engine().dispose()


def evidence(client,path):
    return _ok(client.get(path))['incident_evidence']


def withdraw(client,station):
    _,url,current,_,sensor = station
    with Session(engine()) as db:
        grant = db.get(IndustryObservationGrant,current()['grant_id'])
        command = dict(sensor,source_id=grant.source_id,extractor_id=grant.extractor_id,
                       source='camera',metric='smoke_probability',threshold=.5,
                       bound=False,version=grant.version)
    _ok(client.put(url+'/observation-grants',json=command))


@pytest.mark.parametrize('issue',[dict(visibility='limited'),dict(visibility='unknown'),
                                   dict(observation_issue='frozen'),dict(observation_issue='stale')])
def test_poor_view_retries_and_new_photo_survives_reload_and_revocation(client,station,monkeypatch,issue):
    wid,_,current,change,_ = station
    task = opening(client,station)
    monkeypatch.setattr(worker,'infer',lambda *args:[{**quiet(),**issue}])
    assert worker.watch_once(wid)
    assert not current()['supplement']
    assert evidence(client,task)['supplement_waiting']==1
    assert not worker.watch_once(wid)
    retry(wid)
    monkeypatch.setattr(worker,'capture',lambda *args:[(now(),picture(123))])
    monkeypatch.setattr(worker,'infer',lambda *args:[quiet()])
    assert worker.watch_once(wid)
    process(wid)
    engine().dispose()
    record = evidence(client,task)
    assert not record.get('supplement_waiting')
    original, = [r for r in record['items'] if r.get('origin')]
    alternative, = [r for r in record['items'] if r.get('supplement')]
    assert alternative['coverage']=='inside' and alternative['basis']
    assert original['camera_name']=='东坡摄像头'
    assert client.get(task+'/frames/'+original['frame']).content==picture(70)
    image = task+'/frames/'+alternative['frame']
    assert client.get(image).content==picture(123)
    _ok(change('stop'))
    # Stopping future captures preserves the case file. Revoking access does not.
    assert client.get(image).content==picture(123)
    withdraw(client,station)
    assert client.get(image).status_code==404
    assert not any(r.get('supplement') for r in evidence(client,task)['items'])


@pytest.mark.parametrize('alarm,other_case',[(False,True),(True,True),(True,False)])
def test_late_targeted_view_cannot_migrate_to_another_incident_or_revised_location(
        client,station,monkeypatch,alarm,other_case):
    wid,url,_,_,sensor = station
    target = opening(client,station)
    # Move the boundary, without altering the gateway's timestamp or the signed image.
    with Session(engine()) as db,db.begin():
        task = db.get(IndustryTask,target.rsplit('/',1)[1])
        task.created_at = now()-timedelta(minutes=16)
    other = None
    if other_case:
        _ingest(client,sensor,{'smoke_concentration':90},age=0)
        process_workspace(wid)
        other, = [url+'/tasks/'+r['id'] for r in _ok(client.get(url+'/tasks'))['items'] if not target.endswith(r['id'])]
    if not alarm:
        monkeypatch.setattr(worker,'infer',lambda *args:[quiet()])
    assert worker.watch_once(wid)
    process(wid)
    engine().dispose()
    item, = [r for r in evidence(client,target)['items'] if r.get('supplement')]
    assert item['review_only'] and item['verdict']=='unknown' and item['use']=='仅供回顾'
    assert not item['triggered']
    image = '/frames/'+item['frame']
    assert client.get(target+image).status_code==200
    if other:
        assert not any(r.get('frame')==item['frame'] for r in evidence(client,other)['items'])
        assert client.get(other+image).status_code==404
    tasks = [url+'/tasks/'+r['id'] for r in _ok(client.get(url+'/tasks'))['items']]
    assert len(tasks)==1+other_case+alarm
    if alarm:
        separate, = [path for path in tasks if path not in (target,other)]
        actual, = [r for r in evidence(client,separate)['items'] if r.get('frame')==item['frame']]
        assert actual['triggered'] and actual['origin'] and actual['verdict']=='alarm'
        assert not actual.get('supplement') and not actual.get('review_only')
    _ok(client.post(target+'/place', json=dict(version=_ok(client.get(target))['version'], revision=1,
        request_id=str(uuid4()), latitude=23.99, longitude=117., reason='现场更正')))
    assert not any(r.get('supplement') for r in evidence(client,target)['items'])
    assert client.get(target+image).status_code==404
    if other:
        assert client.get(other+image).status_code==404
    if alarm:
        assert client.get(separate+image).status_code==200


def test_same_incident_alarm_can_join_when_position_still_matches(client,station):
    wid,url,_,_,_ = station
    target = opening(client,station)
    assert worker.watch_once(wid)
    process(wid)
    assert len(_ok(client.get(url+'/tasks'))['items'])==1
    linked, = [r for r in evidence(client,target)['items'] if r.get('supplement')]
    assert linked['triggered'] and linked['verdict']=='alarm' and not linked.get('review_only')


def test_low_detail_alarm_is_preserved_but_never_fills_other_view(client,station,monkeypatch):
    wid,_,current,_,_ = station
    task = opening(client,station)
    monkeypatch.setattr(worker,'infer',lambda *args:[dict(quiet(),visibility='limited',alarm=True,follow_up=True,
        category='broad',smoke_probability=.76,reason='疑似烟雾')])
    assert worker.watch_once(wid)
    assert current()['latest']['alarm'] and not current()['supplement']
    process(wid)
    record = evidence(client,task)
    assert not any(r.get('supplement') for r in record['items'])
    assert record['supplement_waiting']==1
    assert any(r.get('picture_issue')=='画面细节不足' and r['triggered'] for r in record['items'])


def test_only_eligible_photo_selected_and_alarm_always_wins():
    bad = dict(quiet(),visibility='limited',category='weak',smoke_probability=.32)
    good = quiet()
    batch = [(now(),b'a'),(now(),b'b')]
    assert worker._select_frame(None,None,batch,[good,bad],True,supplement=True)==0
    assert worker._select_frame(None,None,batch,[good,dict(bad,alarm=True)],True,supplement=True)==1
