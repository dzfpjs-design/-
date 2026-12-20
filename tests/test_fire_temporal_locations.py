"""Two separate clock-verified weak hints on one uninterrupted camera read."""
from datetime import timedelta
from hashlib import sha256
from time import sleep
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_temporal_locations import ReviewWindow, uninterrupted, window_for
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import now
from generic_agents.worker import process_once
from tests.test_fire_continuous_watch import start
from tests.test_fire_batch_locations import _original
from tests.test_fire_continuity import alarms
from tests.test_fire_hint_priority import _hint_images, _prediction, _raise_blocked
from tests.test_fire_review import _change, _endpoint, _media
from tests.test_fire_sampling import _sample
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok


LEFT = [.08, .11, .18, .21]
RIGHT = [.68, .31, .78, .41]
THIRD = [.34, .52, .44, .62]


def _stream(client, station, monkeypatch, mode=None):  # noqa: F811
    wid, current, change = start(client, station)
    path = _endpoint(station[1], current)
    if mode == 'blind':
        _sample(client, path)
    shots = {}
    started = []

    def shot(number, ms, area, earlier=None, score=.08):
        at = started[0] + timedelta(milliseconds=ms)
        raw = _media(number)
        # A small shift within each region, not a fixed repeated box.
        box = area if earlier else [area[0]+.02, area[1], area[2]+.02, area[3]]
        result = _prediction(smoke_probability=score, box=None, secondary_score=.82,
                             secondary_box=box, observation_issue='single_frame')
        if earlier:
            result['temporal_review'] = dict(
                earlier=shots[_media(earlier)][0].isoformat(), prior_sha=sha256(_media(earlier)).hexdigest(),
                box=area, kind='secondary')
        shots[raw] = at, result
        return at, raw

    def submit_batch(submit, *frames):
        capture = Capture()
        capture.extend(frames)
        for at, _ in frames:
            elapsed = round((at-started[0]).total_seconds()*1000)
            capture.media.append((elapsed*1000, 1+elapsed//100))
        # Exercise normal camera receipt checks; no future capture may be sent.
        sleep(max(0, (frames[-1][0]-now()).total_seconds()) + .01)
        submit(capture)

    def stream(gateway, channel, deadline, validate, submit):
        started.append(now())
        submit_batch(submit, shot(1, 0, LEFT, score=.17),
                     shot(2, 200, RIGHT), shot(3, 400, THIRD))
        submit_batch(submit, shot(4, 2000, LEFT, 1))
        # A stronger repeat at the left cannot hide a second confirmed pair.
        competing = [shot(5, 2400, LEFT, 1, .18), shot(6, 2600, RIGHT, 2)]
        if mode == 'alarm':
            at, raw = shot(10, 2700, THIRD, score=.96)
            shots[raw][1].update(category='alert', alarm=True, follow_up=True, box=THIRD,
                                 follow_up_box=THIRD, observation_issue=None)
            submit_batch(submit, *competing, (at, raw))
            return
        submit_batch(submit, *competing)
        # Neither a repeat nor a third point can roll the window forward.
        submit_batch(submit, shot(7, 3000, RIGHT, 2), shot(8, 3200, THIRD, 3),
                     shot(9, 3400, LEFT, 1))

    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'read_segment', stream)
    monkeypatch.setattr(video, 'infer', lambda batch, *args: [dict(shots[raw][1]) for _,raw in batch])
    assert video.watch_once(wid)
    while process_once(workspace_id=wid, kinds=['process_observation'], deliver=False):
        process_workspace(wid)
    return wid, current, change, path, started[0]


def test_second_area_is_visible_and_reviewable_without_an_alarm(client, station, monkeypatch):  # noqa: F811
    wid, current, change, path, start_time = _stream(client, station, monkeypatch)
    photos = _hint_images(client, path, current)
    assert [next(i for i in range(1, 10) if raw == _media(i)) for raw in photos] == [6, 4, 1]
    assert _ok(client.get(station[1]+'/alerts'))['total'] == 0
    assert _ok(client.get(station[1]+'/tasks'))['items'] == []
    right, left, single = _ok(client.get(path+'?view=hints'))['frames']
    assert right['area'] == RIGHT and right['interval_ms'] == 2400
    assert 'comparison' not in right and 'prior_sha' not in right
    assert left['area'] == LEFT and left['interval_ms'] == 2000 and 'area' not in single
    assert current()['frame']['focus'] == RIGHT
    with Session(engine()) as db:
        row = db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        assert row.data['last_temporal'] == (start_time+timedelta(seconds=2)).isoformat()
        assert row.data['sent']['at'] == start_time.isoformat()
    _change(client, path, 'hint_label', frame_id=right['id'], label='uncertain')
    engine().dispose()
    saved, = _ok(client.get(path+'?view=examined'))['frames']
    assert (saved['id'], saved['area'], saved['label']) == (right['id'], RIGHT, 'uncertain')
    link = path+'/hint/'+right['id']
    assert client.get(link).content == _media(6)
    assert _hint_images(client, path, current) == [_media(4), _media(1)]
    _ok(change('stop'))
    assert client.get(link).status_code in (403,404,409)


@pytest.mark.parametrize('mode', ['alarm', 'blind'])
def test_primary_wins_and_no_bonus_during_blind_sampling(client, station, monkeypatch, mode):  # noqa: F811
    wid, current, _, path, _ = _stream(client, station, monkeypatch, mode)
    hints = _hint_images(client, path, current)
    if mode == 'alarm':
        assert hints == [_media(4), _media(1)]
        (signal, task), = alarms(wid).items()
        assert _original(client, station[1], task, signal) == _media(10)
        assert current()['latest']['alarm']
    else:
        # An independently sampled original belongs only in blind review.
        # Its position in the first batch depends on the camera scope.
        spot = _ok(client.get(path+'?view=spot'))
        assert spot['spot'] == current()['pending_spot'] == 1
        frame, = spot['frames']
        original = client.get(path+'/spot/'+frame['id']).content
        assert original in [_media(1), _media(2), _media(3)]
        assert hints == [image for image in (_media(4), _media(1)) if image != original]
        assert _media(6) not in hints
        assert not alarms(wid)
        assert 'focus' not in current()['frame']


def test_distinct_pair_needs_two_new_originals_and_both_boxes_clear_of_the_old_position():
    start = now()
    window = ReviewWindow()
    window.anchor = (start, [LEFT, LEFT], {'a', 'b'})
    after = start + timedelta(seconds=4)
    separate = (after, [RIGHT, RIGHT], {'c', 'd'})
    options = {1: separate, 2: (after, [LEFT, RIGHT], {'e', 'f'}),
               3: (after, [RIGHT, RIGHT], {'b', 'g'}),
               4: (start+timedelta(seconds=120), [RIGHT, RIGHT], {'h', 'i'})}
    assert window.additional(options, start.isoformat()) == {1}
    assert not window.additional(options, after.isoformat())
    assert not ReviewWindow().additional(options, start.isoformat())


def test_damaged_or_static_pair_never_enables_a_second_photo():
    row = SimpleNamespace(workspace_id='one', channel_id='camera', data={'proof':'view'})
    view = ReviewWindow()
    first = now()
    later = first+timedelta(seconds=2)
    base = _prediction(secondary_box=RIGHT, smoke_probability=.08)
    assert not view.candidates(row, [(first, _media(1))], [base], .5)
    for change in (dict(observation_issue='frozen'), dict(observation_issue='stale'),
                   dict(signal_missing=True), dict(view_changed=True), dict(adjacent={'side':'left'}),
                   dict(view_stable=False), dict(visibility='limited'), dict(comparison_failed=True)):
        assert not uninterrupted([base, {**base, **change}])
    for at, area in ((first, RIGHT), (first, LEFT), (later, RIGHT)):
        match = dict(kind='secondary', earlier=at.isoformat(), prior_sha=sha256(_media(1)).hexdigest(),
                     box=area, media_interval_us=2_000_000)
        bad = dict(base, temporal_review=match, secondary_box=area)
        assert not view.candidates(row, [(later, _media(2))], [bad], .5)


def test_only_successive_batches_of_one_authorized_read_share_an_anchor():
    memory = {}
    bound = ('grant-1', 'receipt-1')
    original = window_for(memory, bound, 1)
    assert window_for(memory, bound, 2) is original
    for new, sequence in ((bound, 4), (('grant-2', 'receipt-1'), 5), (('grant-2', 'receipt-2'), 6)):
        previous = memory['temporal']
        assert window_for(memory, new, sequence) is not previous


@pytest.mark.parametrize('kind', ['secondary', 'paired'])
def test_pair_rechecked_against_the_actual_preceding_location_and_clock(kind):
    row = SimpleNamespace(workspace_id='one', channel_id='camera', data={'proof':'view'})
    start = now()
    view = ReviewWindow()
    early = [.66, .31, .76, .41]
    def detection(box):
        return (_prediction(secondary_box=box, smoke_probability=.08) if kind == 'secondary' else
                _prediction(box=box, smoke_probability=.28, secondary_score=.3, secondary_box=box))
    assert not view.candidates(row, [(start, _media(1))], [detection(early)], .5)
    match = dict(kind=kind, earlier=start.isoformat(), prior_sha=sha256(_media(1)).hexdigest(),
                 box=RIGHT, media_interval_us=2_000_000)
    final = [(start+timedelta(seconds=2), _media(2))]
    result = dict(detection(RIGHT), temporal_review=match)
    assert 0 in view.candidates(row, final, [result], .5)
    for change in (dict(box=THIRD), dict(prior_sha='0'*64), dict(media_interval_us=3_000_000)):
        broken = dict(result, temporal_review={**match, **change})
        assert not view.candidates(row, final, [broken], .5)
