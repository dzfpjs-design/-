"""Only pending, unassigned, nonblind hints can be magnified."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_hints as hints, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_watch_focus import location, review_cue
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.models import now
from tests.test_fire_hint_priority import _prediction
from tests.test_fire_review import _change, _endpoint, _media
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def candidate(**fields):
    return _prediction(**dict({'secondary_score':.21, 'observation_issue':'single_frame'}, **fields))


def test_cue_uses_bounded_overlapping_boxes_and_never_changes_focus():
    data = candidate()
    assert review_cue(data) == data['box']
    assert review_cue(candidate(secondary_score=.4)) == data['secondary_box']
    assert review_cue(candidate(smoke_probability=.2, secondary_score=.05)) == data['box']
    assert review_cue(candidate(secondary_score=.35)) == data['box']
    assert location(data,.5) is None
    for field, values in {
        'secondary_score': [.049, .5, None, float('nan'), True],
        'smoke_probability': [.1999, .5, float('inf'), True],
        'threshold': [.49, .51, None], 'follow_up': [True],
        'box': [[.1,.2,.1,.3], [.6,.7,.9,.9], [0,0,1,1], None],
        'secondary_box': [[False,0,.25,.3], [.1,.2,.1], [0,0,1,1], None],
    }.items():
        for value in values:
            assert review_cue(candidate(**{field:value})) is None


def test_no_cue_on_degraded_blind_or_stale_evidence():
    stamp = now()
    row = SimpleNamespace(id='watch', data=dict(activation='one'))
    photo = SimpleNamespace(signal='capture',workspace_id='ws',scope='scope',
        observed=stamp,task_id=None,label=None,data=dict(photo='id',sha='a'*64,features=candidate()))
    for flags in [dict(signal_missing=True),dict(observation_issue='frozen'),dict(view_changed=True),
                  dict(visibility='limited'),dict(comparison_failed=True),dict(learned=True),
                  dict(alarm=True),dict(follow_up=True),dict(category='insufficient')]:
        frame = deepcopy(photo)
        hints.mark(frame,row,candidate(**flags),None)
        assert 'review_cue' not in frame.data
    frame = deepcopy(photo)
    hints.mark(frame,row,candidate(),None)
    assert hints._magnifier(frame,row) == candidate()['box']
    row.data['sampling'] = dict(until=(stamp+timedelta(minutes=1)).isoformat())
    assert hints._magnifier(frame,row) is None
    hints.mark(photo,row,candidate(),None)
    assert 'review_cue' not in photo.data
    del row.data['sampling']
    row.data['activation'] = 'two'
    assert hints._magnifier(frame,row) is None
    row.data['activation'] = 'one'
    frame.data['review_cue']['box'] = [.1,.1,.2,.2]
    assert hints._magnifier(frame,row) is None
    with pytest.raises(HTTPException) as exc:
        hints.validate(frame)
    assert exc.value.status_code == 409


def test_hint_does_not_become_a_label_comparison_or_alarm(client, station, monkeypatch):
    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    monkeypatch.setattr(worker,'capture',lambda *a:[(now(),_media(47))])
    monkeypatch.setattr(worker,'infer',lambda *a:[candidate()])
    assert worker.watch_once(wid)
    process(wid)
    engine().dispose()
    info = _ok(client.get(path+'?view=hints'))
    item, = info['frames']
    assert info['hints'] == 1 and info['spot'] == 0
    assert item['review_cue'] == candidate()['box']
    assert not {'area','comparison','region','score'} & item.keys()
    assert current.staff.get(path+'?view=hints').status_code == 403
    _change(client,path,'hint_label',frame_id=item['id'],label='smoke')
    engine().dispose()
    saved, = _ok(client.get(path+'?view=confirmed'))['frames']
    assert not {'review_cue','region','comparison'} & saved.keys()
    with Session(engine()) as db:
        record = db.get(FireFrame,item['id'])
        assert record.label == 'smoke' and 'review_cue' in record.data
        assert not {'region','focus','temporal'} & record.data.keys()
        assert not db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid))
