"""Primary alarms survive an interruption elsewhere in the same camera read."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, now
from generic_agents.worker import process_once
from tests.test_fire_batch_locations import _original
from tests.test_fire_continuity import alarms
from tests.test_fire_review import _media
from tests.test_fire_wide_position import SMALL_LEFT, SMALL_RIGHT
from tests.test_industry_tasks import _post
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok


def _alarm(box, score):
    return dict(smoke_probability=score, secondary_score=.9, follow_up_box=box, box=box,
                alarm=True, category='alert', follow_up=True, visibility='detail', reason='疑似烟雾')


def _break(kind):
    # Even a high-scoring offline status card cannot replace an alarm on a real image.
    if kind == 'offline':
        return dict(_alarm(SMALL_RIGHT, .98), signal_missing=True, visibility='limited')
    return dict(smoke_probability=.08, secondary_score=.09, alarm=False, follow_up=False,
                category='insufficient', visibility='detail', view_changed=True, reason='镜头转向')


def _read(wid, monkeypatch, frames, *following, verified=False, disconnect=False):
    def batch(items):
        return [(now(), _media(serial)) for serial, _ in items]

    def segment(gateway, channel, deadline, validate, submit):
        for items in (frames, *following):
            validate()
            submit(batch(items))
        if disconnect:
            raise EOFError('stream ended')

    predictions = {_media(serial): result for items in (frames, *following) for serial, result in items}

    def infer(pictures, context, *args):
        results = [dict(predictions[raw]) for _, raw in pictures]
        if verified:
            from generic_agents.fire_area_guard import observe
            from tests.test_fire_area_guard import ORIGIN
            window = context['_segment']
            window['area_checked'] = True
            for result in results:
                if not result.get('view_changed') and not result.get('signal_missing'):
                    result['view_stable'] = True
                observe(window['area'], ORIGIN, result)
        return results

    monkeypatch.setattr(video, 'infer', infer)
    if following or disconnect:
        monkeypatch.setattr(video, 'read_segment', segment)
    else:
        monkeypatch.setattr(video, 'capture', lambda *args: batch(frames))
    assert video.watch_once(wid)
    for _ in predictions:
        if not process_once(workspace_id=wid, kinds=['process_observation'], deliver=False):
            break
        process_workspace(wid)
    engine().dispose()
    return alarms(wid)


@pytest.mark.parametrize('kind', ['offline', 'pan'])
@pytest.mark.parametrize('where', [2, 0, 1], ids=['after', 'before', 'between'])
def test_two_alarms_keep_separate_originals_across_a_broken_read(
        client, station, monkeypatch, kind, where):  # noqa: F811
    wid, url, current, _, _ = station
    # Same pixel coordinates are unrelated across a break.
    frames = [(1, _alarm(SMALL_LEFT, .96)), (2, _alarm(SMALL_LEFT if where == 1 else SMALL_RIGHT, .79))]
    frames.insert(where, (3, _break(kind)))
    entries = _read(wid, monkeypatch, frames)
    assert len(entries) == len(set(entries.values())) == 2
    assert {_original(client, url, task, signal) for signal, task in entries.items()} == {_media(1), _media(2)}
    for task in entries.values():
        assert _ok(client.get(url+'/tasks/'+task))['alert']['waiting']
    latest = current()['latest']
    assert latest['signal'] in entries and latest['count'] == 3
    if kind == 'offline' and where == 2:
        assert latest['signal_status'] == 'missing'
    if kind == 'pan':
        assert latest['view_changed']
    with Session(engine()) as db:
        frames = db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.video.frame')).all()
        assert len(frames) == 2
        assert all(not a.data.get('signal_missing') and not a.data.get('continuity') for a in frames)


@pytest.mark.parametrize('verified, expected', [
    pytest.param(True, {2, 4, 7}, id='verified-return'),
    pytest.param(False, {2, 4, 5, 7}, id='missing-reference'),
])
def test_interrupted_segment_only_last_view_keeps_its_own_deadline(
        client, station, monkeypatch, verified, expected):  # noqa: F811
    from generic_agents.fire_area_guard import read
    from tests.test_fire_area_guard import ORIGIN
    from tests.test_fire_continuous_watch import start
    wid, url, _, _, _ = station
    start(client, station)
    left, right = _alarm(SMALL_LEFT, .95), _alarm(SMALL_RIGHT, .88)
    # Only a verified return lets frame 4 suppress frame 5. Without a
    # reference, retain that first unconfirmed photo after the pan.
    received = _read(wid, monkeypatch, [(1, left), (2, left), (3, _break('pan')), (4, right)],
                     [(5, right)], [(6, right), (7, left)], verified=verified)
    assert len(received) == len(set(received.values())) == len(expected)
    photos = {_original(client, url, task, signal) for signal, task in received.items()}
    assert photos == {_media(i) for i in expected}
    with Session(engine()) as db:
        watch = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        if verified:
            assert read(db, watch)['origin'] == ORIGIN
            assert 'area_hold' not in watch.data
            assert not watch.data['latest'].get('view_changed')
        else:
            assert watch.data['area_hold'] == 'reset'
            assert watch.data['latest']['view_changed'] and watch.data['latest']['last_view_changed']


def test_prefix_repeat_and_replayed_bytes_do_not_issue_duplicate_tasks(
        client, station, monkeypatch):  # noqa: F811
    from tests.test_fire_sampling import _due
    wid, url, _, _, _ = station
    left, right = _alarm(SMALL_LEFT, .96), _alarm(SMALL_RIGHT, .79)
    received = _read(wid, monkeypatch, [(1, left)])
    assert len(received) == 1
    _due(wid)
    # Same scene before the break. A stronger cached peak must not displace
    # a fresh alarm or appear again on the far side of the interruption.
    current = _read(wid, monkeypatch, [(2, left), (3, _break('offline')), (1, left), (4, right)])
    (signal, task), = current.items()-received.items()
    assert task not in received.values()
    assert _original(client, url, task, signal) == _media(4)
    _due(wid)
    after = _read(wid, monkeypatch, [(5, left), (6, _break('pan')), (5, left)])
    (signal, task), = after.items()-current.items()
    assert task not in current.values()
    assert _original(client, url, task, signal) == _media(5)


@pytest.mark.parametrize('kind', ['offline', 'pan'])
def test_break_rearms_the_first_recovered_photo_only(client, station, monkeypatch, kind):  # noqa: F811
    from tests.test_fire_sampling import _due
    wid, url, current, _, _ = station
    left = _alarm(SMALL_LEFT, .96)
    initial = _read(wid, monkeypatch, [(1, left)])
    (signal, task), = initial.items()
    path = url + '/tasks/' + task
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    assert _post(duty, path, _ok(duty.get(path)), 'accept')['status'] == 'in_progress'
    _due(wid)
    # A break AFTER a repeat cannot retroactively make it a new emergency.
    assert _read(wid, monkeypatch, [(2, left), (3, _break(kind))]) == initial
    with Session(engine()) as db:
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        assert row.data['alarm_interrupted'] and not row.data['plume']
        assert row.data['sent']['signal'] == signal
    _due(wid)
    recovered = _read(wid, monkeypatch, [(4, _break(kind)), (5, left)])
    (new_signal, new_task), = recovered.items() - initial.items()
    assert new_task != task
    assert _original(client, url, new_task, new_signal) == _media(5)
    assert _ok(client.get(url + '/tasks/' + new_task))['alert']['waiting']
    _due(wid)
    assert _read(wid, monkeypatch, [(6, left)]) == recovered
    _due(wid)
    (_, other_task), = _read(wid, monkeypatch, [(7, _alarm(SMALL_RIGHT, .81))]).items() - recovered.items()
    assert other_task not in recovered.values()


def test_continuous_area_change_cannot_bridge_an_outage(client, station, monkeypatch):  # noqa: F811
    from tests.test_fire_continuous_watch import start
    wid, url, _, _, _ = station
    start(client, station)
    compact = _alarm([.1, .1, .48, .49], .96)
    wide = dict(_alarm([.1, .1, .49, .49], .96), category='broad')
    entries = _read(wid, monkeypatch, [(1, compact)], [(2, wide), (3, _break('offline'))],
                    [(4, compact)], [(5, wide)], [(6, wide), (7, _alarm(SMALL_RIGHT, .81))])
    assert len(entries) == len(set(entries.values())) == 3
    assert {_original(client, url, task, signal) for signal, task in entries.items()} == {
        _media(1), _media(4), _media(7)}


@pytest.mark.parametrize('kind, suffix', [('pan', [1]), ('offline', [2, 1]), ('offline', [1, 4])])
def test_replayed_peak_is_owned_by_first_valid_view(client, station, monkeypatch, kind, suffix):  # noqa: F811
    wid, url, current, _, _ = station
    frames = {1: _alarm(SMALL_LEFT, .95), 2: _alarm(SMALL_LEFT, .81), 3: _break(kind),
              4: _alarm(SMALL_RIGHT, .90)}
    entries = _read(wid, monkeypatch, [(i, frames[i]) for i in [1, 2, 3, *suffix]])
    expected = {1, 4} if 4 in suffix else {1}
    assert len(entries) == len(set(entries.values())) == len(expected)
    assert {_original(client, url, task, signal) for signal, task in entries.items()} == {_media(i) for i in expected}
    latest = current()['latest']
    assert latest['signal'] in entries
    # The selected status photo cannot be the replay from after a view break.
    with Session(engine()) as db:
        watch = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        assert watch.data['alarm_interrupted'] is (4 not in suffix)


def test_alarm_during_pan_survives_beside_a_stable_alarm_without_flooding(
        client, station, monkeypatch):  # noqa: F811
    from tests.test_fire_sampling import _due
    wid, url, current, _, _ = station
    left = _alarm(SMALL_LEFT, .85)
    right = dict(_alarm(SMALL_RIGHT, .91), view_changed=True)
    moved = dict(_alarm(SMALL_RIGHT, .86), view_changed=True)
    entries = _read(wid, monkeypatch, [(1, left), (2, _break('pan')), (3, right), (4, moved)])
    assert len(entries) == len(set(entries.values())) == 2
    assert {_original(client, url, task, signal) for signal, task in entries.items()} == {_media(1), _media(3)}
    assert current()['latest']['view_changed']
    _due(wid)
    assert _read(wid, monkeypatch, [(5, right), (6, moved)]) == entries
    _due(wid)
    # An independent alarm on return must not cause another dispatch
    # for the already reported pan at the start of the same batch.
    after = _read(wid, monkeypatch, [(7, right), (8, moved), (9, left)])
    (signal, task), = after.items()-entries.items()
    assert task not in entries.values()
    assert _original(client, url, task, signal) == _media(9)


@pytest.mark.parametrize('interruption', ['disconnect', 'expired_lease', 'clock_gap'])
def test_reconnect_during_camera_turn_keeps_first_fresh_alarm_after_replay(
        client, station, monkeypatch, interruption):  # noqa: F811
    from datetime import timedelta
    from tests.test_fire_continuous_watch import start
    from tests.test_fire_sampling import _due
    wid, url, current, _, _ = station
    start(client, station)
    turning = dict(_alarm(SMALL_RIGHT, .88), view_changed=True)
    replay = [(1, turning)]
    initial = _read(wid, monkeypatch, replay, [(2, turning)], disconnect=interruption == 'disconnect')
    (signal, task), = initial.items()
    assert _original(client, url, task, signal) == _media(1)
    assert bool(current()['issue']) == (interruption == 'disconnect')
    if interruption == 'expired_lease':
        _due(wid)
        assert video._claim(wid)
    elif interruption == 'clock_gap':
        with Session(engine()) as db, db.begin():
            row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
            row.data = dict(row.data, received_through=(now()-timedelta(seconds=5)).isoformat())
    _due(wid)
    # Neither repeated old bytes nor a new reader lease can spend the recovery.
    assert _read(wid, monkeypatch, replay, replay) == initial
    assert not current()['issue'] and current()['frame']['signal'] == signal
    _due(wid)
    recovered = _read(wid, monkeypatch, replay, [(3, turning)], [(4, turning)])
    (fresh, new_task), = recovered.items()-initial.items()
    assert _original(client, url, new_task, fresh) == _media(3)
    assert current()['frame']['signal'] == fresh


def test_reconnect_keeps_unconfirmed_alarm_before_return_to_fixed_view(
        client, station, monkeypatch):  # noqa: F811
    from tests.test_fire_continuous_watch import start
    from tests.test_fire_sampling import _due
    wid, url, _, _, _ = station
    start(client, station)
    moving = dict(_alarm(SMALL_RIGHT, .84), view_check='unconfirmed')
    fixed = dict(_alarm(SMALL_LEFT, .95), view_stable=True)
    replay = [(1, moving)]
    initial = _read(wid, monkeypatch, replay, disconnect=True)
    assert len(initial) == 1
    _due(wid)
    # The fixed-view alarm wins the preview. Its arrival cannot hide the
    # first original received while the camera was still being aligned.
    recovered = _read(wid, monkeypatch, replay, [(2, moving), (3, fixed)])
    photos = {_original(client, url, task, signal)
              for signal, task in recovered.items()-initial.items()}
    assert photos == {_media(2), _media(3)}
