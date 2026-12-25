"""PostgreSQL regressions for observation gaps, with controlled JPEGs and scores."""
from datetime import timedelta
from hashlib import sha256
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.models import MediaChannel, VideoReadReservation, now
from tests.test_fire_continuous_watch import picture, start
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


def _fleet(client, station):
    """Add four distinct channels and authorize each via the normal grant and watch APIs."""
    wid, url, current, _, sensor = station
    first = current()
    api = url+'/video-watch'
    with Session(engine()) as db, db.begin():
        gateway = db.get(MediaChannel, first['channel_id']).gateway_id
        extractor = db.get(IndustryObservationGrant, first['grant_id']).extractor_id
        channels = [MediaChannel(workspace_id=wid, gateway_id=gateway, path=f'ridge{i}',
                    data=dict(name=f'山脊{i}', read_authorized=True, generation=1)) for i in range(4)]
        db.add_all(channels)
        db.flush()
        ids = [channel.id for channel in channels]
    for i, channel_id in enumerate(ids):
        source = publish(client, manifest('source', name=f'ridge_scores_{i}',
            allowed_agent_roles=['perception'], description=f'山脊{i}图像识别',
            execution={'adapter':'upload'}, specification={'source_type':'camera', 'timezone':'UTC'}))
        grant = dict(sensor, source_id=source['id'], extractor_id=extractor,
                     source='camera', metric='smoke_probability', threshold=.5)
        _ok(client.put(url+'/observation-grants', json=grant))
        row, = [r for r in _ok(client.get(api))['rows'] if not r['active']]
        option = next(c for c in row['channels'] if c['id'] == channel_id)
        body = {key:row[key] for key in ('grant_id','grant_version','version')}
        _ok(client.put(api, json=dict(body, action='start', continuous=True, channel_id=channel_id,
                                      monitoring_consent=option['continuous_consent'])))
    fleet = {first['channel_id'], *ids}
    assert {r['channel_id'] for r in _ok(client.get(api))['rows']
            if r['current'] and r['continuous']} == fleet
    return fleet


def _segment(submit):
    ordinal = 0

    def send(*items):
        nonlocal ordinal
        capture = Capture()
        for stamp, image in items:
            ordinal += 1
            capture.append((stamp, image))
            capture.media.append((round(stamp.timestamp()*1_000_000), ordinal))
        submit(capture)
    return send


def _frames(monkeypatch):
    red, amber, white, quiet = [picture(color)[0][1] for color in ('red','orange','white','black')]

    def blocked(p, identity, lease, stage, exc):
        raise exc

    def infer(batch, *args):
        rows = []
        for _, raw in batch:
            hot = raw != quiet
            box = [.05,.05,.55,.55] if raw != white else [.1,.1,.18,.18]
            rows.append(dict(smoke_probability=.84 if hot else .01, secondary_score=.77 if hot else .01,
                             alarm=hot, follow_up=hot, box=box if hot else None,
                             follow_up_box=box if hot else None, visibility='detail',
                             category=('alert' if raw == white else 'broad') if hot else 'insufficient',
                             reason='画面复核'))
        return rows

    monkeypatch.setattr(video, 'infer', infer)
    monkeypatch.setattr(video, '_blocked', blocked)
    return red, amber, white, quiet


def _confirm(client, station, images):
    wid, url, *_ = station
    for _ in images:
        process(wid)
    engine().dispose()
    with Session(engine()) as db:
        frames = db.scalars(select(FireFrame).filter_by(workspace_id=wid)).all()
        alarms = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid)).all()
        assert len(frames) == len(alarms) == len(images)
        assert {f.data['sha'] for f in frames} == {sha256(raw).hexdigest() for raw in images}
        assert {a.signal_id for a in alarms} == {f.signal for f in frames}
        assert len({a.task_id for a in alarms}) == len(images)
    assert _ok(client.get(url+'/alerts'))['total'] == len(images)


@pytest.mark.parametrize('readers, seconds', [(4, 12), (8, 30)])
def test_fifth_camera_rotation_replay_then_one_hot_frame(client, station, monkeypatch, readers, seconds):
    monkeypatch.setattr(video.settings(), 'video_watch_readers', readers)
    wid, current, _ = start(client, station)
    target = current()['channel_id']
    fleet = _fleet(client, station)
    red, _, white, quiet = _frames(monkeypatch)
    seen = []

    def read(gateway, channel, deadline, validate, submit):
        validate()
        send = _segment(submit)
        seen.append(channel.id)
        if channel.id != target:
            send((now(), quiet))
        elif len(seen) == 1:
            send((now(), red))
        else:
            # Replayed pixels cannot consume the only opportunity to report new smoke.
            send((now(), red))
            assert current()['latest']['duplicate']
            stamp = now()
            time.sleep(.025)
            send((stamp, quiet), (stamp+timedelta(milliseconds=10), white),
                 (stamp+timedelta(milliseconds=20), quiet))
            assert current()['latest']['alarm']
            send((now(), quiet))

    monkeypatch.setattr(video, 'read_segment', read)
    assert video.watch_once(wid)
    first = current()['frame']['signal']
    engine().dispose()
    wait_until = time.monotonic()+2.05
    for _ in range(4):
        assert video.watch_once(wid)
    assert seen[0] == target and set(seen) == fleet
    time.sleep(max(0,wait_until-time.monotonic()))
    assert video.watch_once(wid)
    assert seen[-1] == target
    result = current()
    assert not result['issue'] and not result['latest']['alarm']
    assert result['frame']['alarm'] and result['frame']['signal'] != first
    with Session(engine()) as db:
        tickets = db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid)).all()
        assert len(tickets) == 6 and {t.data['receipt']['request']['seconds'] for t in tickets} == {seconds}
    _confirm(client, station, [red, white])


def test_gap_measured_from_last_received_not_selected_and_reversed_clock(client, station, monkeypatch):
    wid, current, _ = start(client, station)
    red, amber, _, quiet = _frames(monkeypatch)
    navy = picture('navy')[0][1]

    def read(gateway, channel, deadline, validate, submit):
        send = _segment(submit)
        start_at = now()
        tail = start_at+timedelta(milliseconds=200)
        # All observations must be within this actual lease, never future-dated.
        time.sleep(2.25)
        validate()
        send((start_at, red), (tail, quiet))
        assert current()['latest']['signal']
        send((tail+timedelta(seconds=2), amber))
        assert 'signal' not in current()['latest']
        # A backwards clock breaks continuity even if no camera fault was reported.
        send((tail+timedelta(seconds=1), navy))
        assert current()['latest']['signal']

    monkeypatch.setattr(video, 'read_segment', read)
    assert video.watch_once(wid)
    assert not current()['issue']
    _confirm(client, station, [red, navy])


def test_same_batch_lower_score_after_missing_clock_and_reset(client,station,monkeypatch):
    from generic_agents.fire_media_clock import UNKNOWN
    wid,current,_ = start(client,station)
    red,amber,_,quiet = _frames(monkeypatch)
    new = picture('navy')[0][1]
    default = video.infer
    def infer(batch,*args):
        rows = default(batch,*args)
        for result,(_,raw) in zip(rows,batch):
            if raw==new:
                result['smoke_probability'] = .61
        return rows
    def read(gateway,channel,deadline,validate,submit):
        def send(items):
            frames = Capture()
            for pos,(image,pts) in enumerate(items,1):
                frames.append((now(),image))
                frames.media.append((pts,pos if image==red else pos+1))
                time.sleep(.005)
            validate()
            submit(frames)
        send([(red,9_000_000)])
        send([(amber,9_300_000),(quiet,UNKNOWN),(new,500_000)])
        assert current()['latest']['signal']
        assert current()['latest']['score']==.61
    monkeypatch.setattr(video,'infer',infer)
    monkeypatch.setattr(video,'read_segment',read)
    assert video.watch_once(wid)
    _confirm(client,station,[red,new])


@pytest.mark.parametrize("stalled", [False, True])
def test_read_rotation_retains_pipe_break_after_database_reload(client, station, monkeypatch, stalled):
    from generic_agents.industry_video import IndustryVideoWatch

    wid, current, _ = start(client, station)
    red, amber, _, _ = _frames(monkeypatch)
    seen = []

    def read(gateway, channel, deadline, permit, submit):
        stamp = permit.stamp()
        receipt = stamp
        if seen:
            assert timedelta(0) < stamp-seen[0] < timedelta(seconds=2)
            if stalled:
                time.sleep(max(0, 2.1 - (stamp-seen[0]).total_seconds()))
                receipt = permit.stamp()
                assert receipt-seen[0] > timedelta(seconds=2)
        batch = Capture()
        batch.append((stamp, amber if seen else red))
        batch.deliveries.append(receipt)
        batch.media.append((0, 1))
        permit()
        submit(batch)
        seen.append(stamp)
        engine().dispose()
        with Session(engine()) as db:
            data = db.scalars(select(IndustryVideoWatch).filter_by(workspace_id=wid)).one().data
            assert data["analyzed_through"] == stamp.isoformat()
            assert data["received_through"] == receipt.isoformat()

    monkeypatch.setattr(video, "read_segment", read)
    assert video.watch_once(wid)
    first = current()["frame"]["signal"]
    assert video.watch_once(wid)
    assert len(seen) == 2 and not current()['issue']
    assert (current()["frame"]["signal"] != first) is stalled
    _confirm(client, station, [red, amber] if stalled else [red])
