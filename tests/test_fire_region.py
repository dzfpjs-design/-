from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from generic_agents.db import engine
from generic_agents.fire_learning import train,localized
from generic_agents.fire_review import Change,FireFrame
from generic_agents.fire_sampling import SpotFrame
from tests.test_industry_video import station,worker,process
from tests.test_fire_learning import _data,_frame
from tests.test_fire_sampling import _read,_sample,_quiet
from tests.test_fire_hints import _shoot
from tests.test_fire_review import _change,_endpoint,_seed
from tests.test_setup_trial import _ok

MATCH = [.16,.22,.25,.29]
OTHER = [.75,.60,.80,.66]


def test_reviewed_location_is_used_without_looking_at_the_answer():
    # An otherwise eligible proposal has much higher support elsewhere.
    assert not localized(_frame(secondary_box=OTHER),MATCH)
    assert localized(_frame(secondary_box=OTHER),OTHER)
    assert localized(_frame(secondary_box=OTHER,smoke_probability=.5),MATCH)
    assert not localized(_frame(secondary_box=OTHER,smoke_probability=.5),OTHER)
    rows = _data()
    rows[4]['region'] = OTHER
    result = train(rows)
    assert result['report']['holdout_positive']==2
    assert result['report']['candidate_hits']==1
    assert result['report']['misplaced']==1
    assert not result['recommended']
    rows[4]['region'] = MATCH
    assert train(rows)==train(_data())
    rows[0]['region'] = OTHER
    with pytest.raises(ValueError,match='至少两起'):
        train(rows)


@pytest.mark.parametrize('box',[[.1,.3,.1,.4],[],[1,0,0,1],[False,0,1,1],['0',0,1,1],
                                [0,0,1,2],[0,0,float('nan'),1],[0,0,1],{}])
def test_invalid_regions(box):
    with pytest.raises(ValueError):
        Change(action='label',label='smoke',request_id=uuid4(),version=0,region=box)


@pytest.mark.parametrize('kind,view',[('spot_label','missed'),('hint_label','confirmed')])
def test_wrong_location_withdraws_active_review_and_supplies_no_release_credit(
        client,station,monkeypatch,kind,view):
    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    if kind=='spot_label':
        _sample(client,path)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db,db.begin():
        labels = _seed(db,wid)
    for item in labels[:-1]:
        _change(client,path,'label',**item)
    before = _change(client,path,'authorize')
    assert before['candidate']['recommended']
    if kind=='spot_label':
        _quiet(wid,monkeypatch,15)
        item, = _read(client,path)['frames']
        bucket,blocked = 'comparison','blocked_by_sample'
    else:
        _shoot(wid,monkeypatch,15)
        item, = _read(client,path,'hints')['frames']
        bucket,blocked = 'hint_check','blocked_by_hint'
    def mark(region):
        return _change(client,path,kind,frame_id=item['id'],region=region,label='smoke')
    marked = mark(MATCH)
    assert marked[bucket]['found']==1
    assert _change(client,path,'publish')['active']
    wrong = mark(OTHER)
    assert wrong[blocked] and not wrong['active']
    assert wrong[bucket]['found']==wrong[bucket]['false']==0 and wrong[bucket]['misplaced']==1
    assert wrong['candidate']==dict(before['candidate'],recommended=False)
    engine().dispose()
    reviewed, = _read(client,path,view)['frames']
    assert reviewed['region']==OTHER
    assert client.post(path,json=dict(action='publish',request_id=str(uuid4()),version=wrong['version'])).status_code==409
    fixed = mark(MATCH)
    assert not fixed[blocked] and not fixed['active']
    record = SpotFrame if kind=='spot_label' else FireFrame
    with Session(engine()) as db,db.begin():
        saved = db.get(record,item['id'])
        saved.data = dict(saved.data,region=[1,1,0,0])
    broken = _ok(client.get(path))
    assert broken[blocked] and not broken['candidate']['recommended']
    assert client.post(path,json=dict(action='publish',request_id=str(uuid4()),version=broken['version'])).status_code==409
    with Session(engine()) as db,db.begin():
        saved = db.get(record,item['id'])
        saved.data = dict(saved.data,region=MATCH)
    assert _change(client,path,'publish')['active']


def test_archived_region_edit_recovery_and_clear(client,station):
    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    assert worker.watch_once(wid)
    process(wid)
    with Session(engine()) as db,db.begin():
        labels = _seed(db,wid)
    item = next(i for i in labels if i['label']=='smoke')
    before = _ok(client.get(path))
    cmd = dict(item,action='label',request_id=str(uuid4()),version=before['version'],region=MATCH)
    for bad in (dict(label='clear'),dict(label='uncertain'),dict(action='publish')):
        assert client.post(path,json=dict(cmd,**bad)).status_code==422
    _ok(client.post(path,json=cmd))
    engine().dispose()
    _ok(client.post(path,json=cmd))
    assert client.post(path,json=dict(cmd,region=OTHER)).status_code==409
    frame, = _read(client,path,'reviewed')['frames']
    assert frame['label']=='smoke' and frame['region']==MATCH
    _change(client,path,'label',region=OTHER,**item)
    with Session(engine()) as db:
        assert db.get(FireFrame,frame['id']).data['region']==OTHER
    _change(client,path,'label',frame_id=frame['id'],label='uncertain',region=None)
    changed, = _read(client,path,'reviewed')['frames']
    assert changed['label']=='uncertain' and 'region' not in changed
    with Session(engine()) as db:
        assert 'region' not in db.get(FireFrame,frame['id']).data
