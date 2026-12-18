"""Recheck weak-signal priority against real watch receipts and the review inbox."""
from datetime import timedelta
from time import sleep

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_worker import process_workspace
from generic_agents.models import now
from tests.test_fire_continuous_watch import picture, start
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint, _seed
from tests.test_industry_observation import _ingest
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def _prediction(**fields):
    return dict(_frame(alarm=False, visibility='detail', category='weak',
                       reason='画面有疑点'), **fields)


def _hint_images(client, path, current):
    engine().dispose()
    page = _ok(client.get(path+'?view=hints'))
    assert current()['pending_hints'] == page['hints'] == len(page['frames'])
    photos = []
    for frame in page['frames']:
        link = path+'/hint/'+frame['id']
        assert current.staff.get(link).status_code == 403
        response = client.get(link)
        assert response.status_code == 200
        photos.append(response.content)
    return photos


def _raise_blocked(p, identity, lease, stage, exc):
    raise exc


def test_auxiliary_only_weak_frame_beats_higher_quiet_primary(client, station, monkeypatch):
    wid, url, current, _, _ = station
    target = picture('gold')[0][1]
    quiet = picture('gray')[0][1]
    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'capture', lambda *a: [(now(), target), (now(), quiet)])
    monkeypatch.setattr(video, 'infer', lambda *a: [
        _prediction(smoke_probability=.12, secondary_score=.82),
        _prediction(smoke_probability=.18, secondary_score=.10, category='insufficient')])
    assert video.watch_once(wid)
    latest = current()['latest']
    assert latest['category'] == 'weak' and latest['score'] == .12 and not latest['alarm']
    process(wid)
    assert _hint_images(client, _endpoint(url, current), current) == [target]
    assert _ok(client.get(url+'/alerts'))['total'] == 0


def _enable_learning(client, station, path):
    # Seed only the archive used for fitting. Let the camera's first real watch
    # receipt below start the cooldown, without backdating it or changing scopes.
    wid, _, _, _, sensor = station
    _ingest(client, sensor, {'smoke_concentration': 87})
    process_workspace(wid)
    with Session(engine()) as db, db.begin():
        labels = _seed(db, wid)
    for item in labels[:-1]:
        _change(client, path, 'label', **item)
    assert _change(client, path, 'authorize')['candidate']['recommended']
    assert _change(client, path, 'publish')['active']


@pytest.mark.parametrize('learned', [False, True], ids=['model-follow-up', 'published-ranker'])
def test_stronger_hint_has_its_own_evidence_without_delaying_alarm(client, station, monkeypatch, learned):
    wid, current, _ = start(client, station)
    url = station[1]
    path = _endpoint(url, current)
    if learned:
        _enable_learning(client, station, path)
    weak = _prediction(smoke_probability=.23, secondary_score=.08, secondary_box=None)
    strong = (_prediction() if learned else
              _prediction(follow_up=True, category='persistent', support_count=2,
                          follow_up_box=_frame()['box']))
    alarm = _prediction(smoke_probability=.81, alarm=True, follow_up=True,
                        category='alert', follow_up_box=_frame()['box'], support_count=1)
    bodies = [picture(color)[0][1] for color in ('orange', 'gray', 'blue', 'green', 'red')]
    decisions = dict(zip(bodies, (weak, weak, strong, strong, alarm), strict=True))
    sent = []
    interval = 10 if learned else 2

    def infer(batch, *args):
        # boost() and the hint rules must run normally on every distinct new input.
        return [dict(decisions[image]) for _, image in batch]

    def stream(gateway, channel, deadline, validate, submit):
        start_at = now()
        for index, image in enumerate(bodies):
            validate()
            if index == 2:
                due = start_at+timedelta(seconds=interval)
                sleep(max(0., (due-now()).total_seconds())+.01)
            stamp = start_at if index == 0 else due if index == 2 else now()
            submit([(stamp, image)])
            latest = current()['latest']
            if index in (1, 3):
                assert not latest.get('signal'), 'A same-tier reminder bypassed cooldown'
                assert '已安排补查' not in latest['reason']
            else:
                assert latest.get('signal'), 'First weak, stronger follow-up and alarm all need evidence'
                sent.append(latest['signal'])
            assert latest['alarm'] == (index == 4)

    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'read_segment', stream)
    monkeypatch.setattr(video, 'infer', infer)
    assert video.watch_once(wid)
    assert len(set(sent)) == 3
    for _ in sent:
        process(wid)
    assert _hint_images(client, path, current) == [bodies[2], bodies[0]]
    with Session(engine()) as db:
        frames = {f.signal: f for f in db.scalars(select(FireFrame).where(
            FireFrame.workspace_id == wid, FireFrame.signal.in_(sent)))}
        first, upgraded, primary = (frames[key] for key in sent)
        assert upgraded.observed-first.observed == timedelta(seconds=interval)
        assert not first.data['learned'] and upgraded.data['learned'] is learned
        assert upgraded.data['features']['follow_up'] is not learned
        assert not primary.data['learned'] and not primary.data.get('hint')
        delivered = db.scalars(select(IndustryAlarm.signal_id).where(
            IndustryAlarm.workspace_id == wid, IndustryAlarm.signal_id.in_(sent))).all()
        assert delivered == [sent[2]]
    assert current()['frame']['signal'] == sent[2]
    assert client.get(url+'/video-watch/'+current()['grant_id']+'/frame/'+sent[2]).content == bodies[4]

def test_secondary_repeats_keep_the_matching_photo_and_leave_room_for_followup(client, station, monkeypatch):
    wid,current,_ = start(client,station)
    images = [picture(color)[0][1] for color in ('gold','gray','blue','orange','green')]
    single = _prediction(smoke_probability=.31, observation_issue='single_frame',needs_observation=True,
                         observation_reason='请补拍同一位置。')
    reason = '连续画面在同一位置出现疑点，请放大补拍。'
    repeated = _prediction(smoke_probability=.12, support_count=2,needs_observation=True,
                           observation_issue='secondary_repeat', observation_reason=reason, reason=reason)
    stronger = _prediction(category='persistent', follow_up=True, support_count=2, follow_up_box=_frame()['box'])
    scores = dict(zip(images,(single,repeated,single,repeated,stronger),strict=True))

    def stream(gateway,channel,deadline,validate,submit):
        for batch in ([images[0]],images[1:3],[images[3]],[images[4]]):
            validate()
            submit([(now(),im) for im in batch])
            row = current()
            result = row['latest']
            assert not result['alarm']
            if batch[0]==images[3]:
                assert not result.get('signal')
                continue
            assert result.get('signal')
            assert not {'isolated_hint','repeated_hint'}.intersection(row['frame'])
            if batch[0]==images[1]:
                assert result['reason']==result['quality']==reason
                assert result['score']==.12
                assert row['frame']['signal']==result['signal']

    monkeypatch.setattr(video,'_blocked',_raise_blocked)
    monkeypatch.setattr(video,'read_segment',stream)
    monkeypatch.setattr(video,'infer',lambda b,*args:[dict(scores[im]) for _,im in b])
    assert video.watch_once(wid)
    for _ in range(3):
        process(wid)
    path = _endpoint(station[1],current)
    assert _hint_images(client,path,current)==[images[4],images[1],images[0]]
    assert all('earlier' not in f for f in _ok(client.get(path+'?view=hints'))['frames'])
    assert _ok(client.get(station[1]+'/alerts'))['total']==0
