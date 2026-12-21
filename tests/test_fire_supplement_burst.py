"""A location request cannot consume an unrelated primary smoke alarm."""
from hashlib import sha256
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import evidence
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.models import Audit,now
from tests.test_fire_obscured_evidence import picture,quiet
from tests.test_fire_other_view import opening,evidence as details,retry
from tests.test_industry_video import station,worker,process  # noqa: F401


def alarm(score, **flags):
    box = [.1,.1,.25,.25]
    return dict(visibility='detail',smoke_probability=score,secondary_score=.79,alarm=True,
                category='alert',reason='疑似烟雾',follow_up=True,box=box,follow_up_box=box,**flags)


def send(wid, monkeypatch, samples):
    def capture(*args):
        photos = []
        for photo,_ in samples:
            time.sleep(.01)
            photos.append((now(),photo))
        return photos
    def unexpected_error(*args):
        raise args[-1]
    monkeypatch.setattr(worker,'_blocked',unexpected_error)
    monkeypatch.setattr(worker,'capture',capture)
    monkeypatch.setattr(worker,'infer',lambda *args:[dict(result) for _,result in samples])
    assert worker.watch_once(wid)
    engine().dispose()


def logs(wid):
    with Session(engine()) as db:
        return {r.object_id:r.data for r in db.scalars(select(Audit).filter_by(
            workspace_id=wid,action='industry.video.frame'))}


@pytest.mark.parametrize('lost',['neither','supplement','independent','quiet','quiet_invalid','boxless'])
def test_mixed_read_keeps_alarm_and_only_credits_successful_original(client,station,monkeypatch,lost):
    wid,url,current,_,_ = station
    path = opening(client,station)
    task = path.split('/')[-1]
    good,bad = picture(120),picture(180)
    quiet_target = lost in ('quiet','quiet_invalid')
    lost_target = lost in ('supplement','quiet_invalid')
    normal = quiet(view_stable=True) if quiet_target else alarm(.64,view_stable=True)
    if lost=='quiet_invalid':
        good = b'truncated jpeg'
    other = alarm(.95,view_check='transition')
    if lost=='boxless':
        other.pop('follow_up_box')
        other.pop('box')
    if lost in ('supplement','independent'):
        original = evidence.save_evidence
        def save(db,p,body,*args,**kwargs):
            if body==(good if lost=='supplement' else bad):
                raise OSError('Unavailable original')
            return original(db,p,body,*args,**kwargs)
        monkeypatch.setattr(evidence,'save_evidence',save)
    send(wid,monkeypatch,[(good,normal),(bad,other)])
    records = logs(wid)
    assert len(records)==(1 if lost_target or lost=='independent' else 2)
    for _ in records:
        process(wid)
    engine().dispose()
    row = current()
    assert row['latest']['alarm'] and not row['issue']
    with Session(engine()) as db:
        watch = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        assert bool(watch.data.get('covered')) == (not lost_target)
        assert bool(watch.data.get('supplement_wait')) == lost_target
        tasks = {t.signal_id:t.task_id for t in db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))}
    target = [k for k,v in records.items() if v.get('supplement_task')==task]
    separate = [k for k in records if k not in target]
    assert len(target)==int(not lost_target)
    assert len(separate)==int(lost!='independent')
    if target:
        log = records[target[0]]
        assert not log.get('picture_issue') and not log.get('view_changed')
        assert row['supplement']['task_id']==task and not row['supplement']['duplicate']
        assert client.get(path+'/frames/'+target[0]).content==good
    else:
        assert not row['supplement']
    if separate:
        signal, = separate
        assert records[signal]['picture_issue']=='unconfirmed' and 'supplement_task' not in records[signal]
        assert tasks[signal]!=task
        assert client.get(url+'/tasks/'+tasks[signal]+'/frames/'+signal).content==bad
        assert not any(r.get('frame')==signal for r in details(client,path)['items'])
        if quiet_target:
            assert row['frame']['signal']==signal and not any(k in tasks for k in target)


def test_already_delivered_supplement_does_not_block_a_new_alarm(client,station,monkeypatch):
    wid,url,current,_,_ = station
    old,new = picture(70),picture(140)
    path = opening(client,station,raw=old)
    shots = [(old,alarm(.64,view_stable=True)),(new,alarm(.95,view_check='transition'))]
    send(wid,monkeypatch,shots)
    result = current()
    assert result['latest']['alarm'] and not result['latest'].get('duplicate')
    signal = result['latest']['signal']
    assert 'supplement_task' not in logs(wid)[signal]
    process(wid)
    with Session(engine()) as db:
        task = db.scalar(select(IndustryAlarm.task_id).filter_by(workspace_id=wid,signal_id=signal))
        assert task and task!=path.split('/')[-1]
    assert client.get(url+'/tasks/'+task+'/frames/'+signal).content==new
    assert details(client,path)['supplement_waiting']==1
    retry(wid)
    send(wid,monkeypatch,[(picture(200),quiet(view_stable=True))])
    assert current()['supplement']['task_id']==path.split('/')[-1]


def test_preference_for_old_fit_cannot_veto_fresh_alarm():
    batch = [(now(),b'a'),(now(),b'b')]
    choices = [alarm(.64,view_stable=True),alarm(.95,view_check='transition')]
    assert worker._select_frame(None,None,batch,choices,True,supplement=True,
                                old={sha256(b'a').hexdigest()})==1


def test_boxless_copy_cannot_move_into_another_view_or_answer_a_request():
    batch = [(now(),b'a'),(now(),b'b'),(now(),b'a')]
    choices = [alarm(.95,view_check='transition'),alarm(.76,view_check='transition'),
               alarm(.95,view_stable=True)]
    for choice in choices:
        choice.pop('follow_up_box')
    groups = [1,1,2]
    assert worker.locations.separate_views(batch,choices,2,[],groups,set(),[]) == (0,[])
    assert worker.locations.separate_views(batch,choices,1,[],groups,set(),[]) == (1,[])
    assert worker._request_index(batch,choices,[0],groups,set()) is None
