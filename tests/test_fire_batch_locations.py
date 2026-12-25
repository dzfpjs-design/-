"""One camera burst can contain several distinct primary alarms on separate photos."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import evidence
from generic_agents.db import engine
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit
from generic_agents.worker import process_once
from tests.test_fire_continuity import alarms
from tests.test_fire_review import _media
from tests.test_fire_wide_position import LEFT, RIGHT, SMALL_RIGHT, watch  # noqa: F401
from tests.test_industry_tasks import _post
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok

LOWER = [.20, .67, .80, .97]


def _read(wid, observe, elapsed, *shots):
    # The watch fixture processes one job. Allow the rest of this burst to reach
    # the application through the normal worker, without sending notifications.
    observe(elapsed, *shots)
    for _ in shots:
        if not process_once(workspace_id=wid, kinds=['process_observation'], deliver=False):
            break
        process_workspace(wid)
    engine().dispose()
    linked = alarms(wid)
    # These bursts contain only primary alarms. Every retained photo must reach
    # a task exactly once, including any less confident second location.
    with Session(engine()) as db:
        frames = db.scalars(select(Audit.object_id).filter_by(
            workspace_id=wid, action='industry.video.frame')).all()
    assert sorted(frames) == sorted(linked)
    return linked


def _original(client, url, task, signal):
    photo = client.get(f'{url}/tasks/{task}/frames/{signal}')
    assert photo.status_code == 200
    return photo.content


def test_two_first_alarms_in_one_burst_keep_separate_photos_and_receipts(client, station, watch):  # noqa: F811
    wid, url, current, _, _ = station
    observe, clock = watch
    first = _read(wid, observe, 0, (1, LEFT, .96), (2, RIGHT, .79))
    assert len(first) == 2, 'One of the two primary alarms disappeared during the same read'
    assert len(set(first.values())) == 2
    photos = {_original(client, url, task, signal): (signal, task) for signal, task in first.items()}
    assert set(photos) == {_media(1), _media(2)}
    left, a = photos[_media(1)]
    right, b = photos[_media(2)]
    path = url + '/tasks/' + a
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    assert duty.get(f'{url}/tasks/{a}/frames/{right}').status_code == 404
    assert duty.get(f'{url}/tasks/{b}/frames/{left}').status_code == 404
    alerts = _ok(duty.get(url + '/alerts'))['items']
    assert {item['id'] for item in alerts} == {a, b}
    for item in alerts:
        notice = item['alert']
        assert notice['waiting'] and not notice['escalated']
        assert datetime.fromisoformat(notice['deadline_at']) == (
            datetime.fromisoformat(notice['started_at']) + timedelta(minutes=2))
    signed = _post(duty, path, _ok(duty.get(path)), 'accept')
    assert signed['status'] == 'in_progress'
    engine().dispose()
    pending, = _ok(duty.get(url + '/alerts'))['items']
    assert pending['id'] == b and pending['alert']['waiting']

    # Fresh pixels and reversed confidence/order should not re-open either alarm.
    assert _read(wid, observe, 35, (3, RIGHT, .97), (4, LEFT, .80)) == first
    clock.elapsed = 130
    process_workspace(wid)
    engine().dispose()
    process_workspace(wid)
    pending, = _ok(duty.get(url + '/alerts'))['items']
    assert pending['id'] == b and pending['alert']['escalated']
    with Session(engine()) as db:
        assert db.scalars(select(Audit.object_id).filter_by(
            workspace_id=wid, action='industry.alert.escalated')).all() == [b]
    assert _ok(duty.get(path))['status'] == 'in_progress'
    assert _original(duty, url, a, left) == _media(1)
    assert _original(duty, url, b, right) == _media(2)

    # A third location must still break through even if both old scores are higher.
    third = _read(wid, observe, 140, (5, LEFT, .99), (6, RIGHT, .90), (7, [.35, .72, .45, .82], .75))
    assert len(third) == 3 and first.items() <= third.items()
    (signal, task), = third.items() - first.items()
    assert task not in {a, b}
    assert _original(duty, url, task, signal) == _media(7)


def test_repeated_same_position_in_one_burst_keeps_strongest_original(client, station, watch):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    # The third box doesn't overlap, but the gap is below 4% of the image.
    first = _read(wid, observe, 0, (1, [.04, .21, .44, .61], .80),
                  (2, LEFT, .96), (3, [.46, .20, .86, .60], .85))
    (signal, task), = first.items()
    assert _original(client, url, task, signal) == _media(2)


def test_mixed_sizes_in_one_burst_keep_both_originals_but_no_duplicate(client, station, watch):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .99), (2, SMALL_RIGHT, .80), (3, LEFT, .83))
    assert len(first) == len(set(first.values())) == 2
    assert {_original(client, url, task, signal) for signal, task in first.items()} == {_media(1), _media(2)}


def test_same_jpeg_with_inconsistent_predictions_cannot_create_two_tasks(client, station, watch):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .96), (1, RIGHT, .79))
    (signal, task), = first.items()
    assert _original(client, url, task, signal) == _media(1)


@pytest.mark.parametrize('remain', [LEFT, RIGHT], ids=['head-stays', 'head-leaves'])
def test_one_region_disappearing_does_not_rearm_the_two_still_visible(station, watch, remain):  # noqa: F811
    wid, _, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .98), (2, RIGHT, .91), (3, LOWER, .79))
    assert len(first) == len(set(first.values())) == 3
    # The lower region was originally the weakest. Dropping the middle region
    # must not erase the weaker one's still-valid reminder interval.
    assert _read(wid, observe, 35, (4, remain, .97), (5, LOWER, .86)) == first
    assert _read(wid, observe, 70, (6, remain, .88), (7, LOWER, .94)) == first


@pytest.mark.parametrize('bad', [1, 2], ids=['highest-score', 'other-location'])
def test_failed_original_is_retried_without_losing_or_repeating_other_alarms(
        client, station, watch, monkeypatch, bad):  # noqa: F811
    wid, url, current, _, _ = station
    observe, _ = watch
    save = evidence.save_evidence
    unavailable = _media(bad)

    def fail_one(db, principal, content, *args, **kwargs):
        if content == unavailable:
            raise OSError('Original unavailable')
        return save(db, principal, content, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(evidence, 'save_evidence', fail_one)
        first = _read(wid, observe, 0, (1, LEFT, .98), (2, RIGHT, .91), (3, LOWER, .79))
    assert len(first) == len(set(first.values())) == 2
    assert {_original(client, url, task, signal) for signal, task in first.items()} == {
        _media(i) for i in (1, 2, 3) if i != bad}
    latest = current()['latest']
    assert latest['signal'] in first and '原图' in latest['quality']
    with Session(engine()) as db:
        failed, = db.scalars(select(Audit).filter_by(
            workspace_id=wid, action='industry.video.photo_failed')).all()
        assert failed.data['error'] == 'OSError'

    # All three locations remain visible on fresh originals. Only the one
    # missing from the operator's queue should produce another task.
    after = _read(wid, observe, 35, (4, LEFT, .98), (5, RIGHT, .91), (6, LOWER, .79))
    assert len(after) == 3 and first.items() <= after.items()
    (signal, task), = after.items() - first.items()
    assert task not in first.values()
    assert _original(client, url, task, signal) == _media(bad + 3)
    assert not current()['latest'].get('quality')


def test_continuous_burst_keeps_pre_alarm_history_separate_for_both_photos(client, station, monkeypatch):  # noqa: F811
    from hashlib import sha256
    from generic_agents import industry_video_worker as video
    from generic_agents.fire_media_clock import Capture
    from generic_agents.fire_onset import FireWindow
    from generic_agents.models import now, VideoReadReservation
    from tests.test_fire_alarm_window import _start
    from tests.test_fire_alarm_areas import item
    from tests.test_industry_video import process

    wid, url, current = _start(client, station)
    positions = {1: LEFT, 4: RIGHT}

    def read(gateway, channel, deadline, validate, submit):
        validate()
        batch = Capture()
        for i in range(5):
            batch.append((now(), _media(i)))
            batch.media.append((10000*i, i+1))
        submit(batch)

    def predict(batch, *args):
        return [dict(smoke_probability=.93 if i == 4 else .84 if i == 1 else .02,
                     alarm=i in positions, category='broad' if i in positions else 'insufficient',
                     secondary_score=.85, box=positions.get(i), follow_up_box=positions.get(i),
                     follow_up=i in positions, reason='疑似烟雾' if i in positions else '未见异常',
                     view_stable=True, visibility='detail') for i in range(len(batch))]

    monkeypatch.setattr(video, 'read_segment', read)
    monkeypatch.setattr(video, 'infer', predict)
    assert video.watch_once(wid)
    assert not current()['window_error']
    process(wid)
    process(wid)
    engine().dispose()
    tasks = alarms(wid)
    assert len(tasks) == len(set(tasks.values())) == 2
    with Session(engine()) as db:
        receipt, = db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid))
        frames = list(db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.video.frame')))
        assert len(frames) == 2
        assert {(r.data['receipt'], r.data['segment_batch']) for r in frames} == {(receipt.id, 1)}
        windows = {w.signal: w for w in db.scalars(select(FireWindow).filter_by(workspace_id=wid))}
        assert set(windows) == set(tasks)
        for signal, task in tasks.items():
            raw = _original(client, url, task, signal)
            i, = [i for i in positions if raw == _media(i)]
            expected = [0] if i == 1 else [2, 3]
            info = windows[signal].data['info']
            assert info['alarm']['sha'] == sha256(raw).hexdigest()
            assert [v['sha'] for v in info['frames']] == [sha256(_media(k)).hexdigest() for k in expected]
            report = item(client, url+'/tasks/'+task, signal)
            assert report['smoke_regions'] == [dict(kind='primary', box=positions[i])]
    _ok(station[3]('stop'))
    for signal, task in tasks.items():
        assert 'smoke_regions' not in item(client, url+'/tasks/'+task, signal)


def test_separated_wide_region_requires_original_and_readable_view():
    from datetime import timezone
    from generic_agents import fire_alarm_areas as areas
    from tests.test_fire_alarm_areas import reading, inputs

    now = datetime.now(timezone.utc)
    args = inputs()
    camera, grant, signal, _ = args
    source = reading(category='broad', box=LEFT, follow_up_box=LEFT)
    assert not areas.capture(*args, source, now)
    record = areas.capture(*args, source, now, multiple=True)
    video = dict(record, alarm_grant=grant.id, category='broad', watch=camera.id, box=LEFT)
    photo = dict(image='photo', sha='sha')
    assert areas.checked(camera, grant, signal, photo, video) == [dict(kind='primary', box=LEFT)]
    for changes in (dict(box=RIGHT), dict(category='alert'), dict(signal_missing=True),
                    dict(view_changed=True), dict(alarm_areas_key='changed')):
        assert not areas.checked(camera, grant, signal, photo, {**video, **changes})
    for changes in (dict(view_changed=True), dict(visibility='limited'), dict(visibility='unknown'),
                    dict(observation_issue='frozen'), dict(signal_missing=True), dict(follow_up_box=RIGHT),
                    dict(box=[0, 0, .9, .9], follow_up_box=[0, 0, .9, .9])):
        assert not areas.capture(*args, {**source, **changes}, now, multiple=True)
    assert areas.distinct(LEFT, [.47, .2, .7, .6])
    assert not areas.distinct(LEFT, [.46999, .2, .7, .6])


def test_wide_envelope_cannot_hide_two_separate_alarm_photos(client, station, watch):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    envelope = [.05, .07, .90, .35]
    left, right = [.09, .15, .20, .30], [.75, .15, .85, .30]
    first = _read(wid, observe, 0, (1, envelope, .97), (2, left, .82), (3, right, .78))
    assert len(first) == 2
    assert {_original(client, url, task, key) for key, task in first.items()} == {_media(2), _media(3)}
    assert _read(wid, observe, 35, (4, left, .78), (5, right, .81), (6, envelope, .98)) == first


def test_unchanged_peer_keeps_its_deadline_even_when_head_disappears(station, watch):  # noqa: F811
    wid, _, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .97), (2, RIGHT, .85))
    assert len(first) == 2
    engine().dispose()
    assert _read(wid, observe, 35, (3, RIGHT, .84)) == first
    assert _read(wid, observe, 70, (4, RIGHT, .84), (5, RIGHT, .81)) == first
    assert len(_read(wid, observe, 185, (6, RIGHT, .85))) == 3


@pytest.mark.parametrize('case', ['left-due', 'right-still-fresh', 'right-due', 'missing', 'corrupt'])
def test_reminder_uses_its_own_photo_time_not_the_stronger_preview(
        client, station, watch, monkeypatch, case):  # noqa: F811
    from itertools import count
    from generic_agents import industry_video_worker as worker, models

    wid, url, current, _, _ = station
    observe, clock = watch
    # Give each clock read a distinct millisecond, then anchor subsequent
    # polls to the two actual saved observations, independent of CPU speed.
    origin, ticks = models.now(), count()
    monkeypatch.setattr(clock, 'now', classmethod(
        lambda cls, tz=None: origin.astimezone(tz) + timedelta(milliseconds=next(ticks))))
    first = _read(wid, observe, 0, (1, LEFT, .97), (2, RIGHT, .85))
    assert len(first) == len(set(first.values())) == 2
    with Session(engine()) as db:
        (left, a), (right, b) = db.execute(select(models.Observation.id, models.Observation.observed_at)
            .where(models.Observation.id.in_(first)).order_by(models.Observation.observed_at)).all()
    assert a < b and current()['frame']['signal'] == left
    assert _original(client, url, first[right], right) == _media(2)
    monkeypatch.setattr(clock, 'now', classmethod(
        lambda cls, tz=None: a.astimezone(tz) + timedelta(seconds=cls.elapsed)))
    assert _read(wid, observe, 120, (3, LEFT, .95), (4, RIGHT, .84)) == first
    if case in ('missing', 'corrupt'):
        with Session(engine()) as db, db.begin():
            row = db.scalars(select(worker.Watch).filter_by(workspace_id=wid)).one()
            data = dict(row.data)
            peers = data.pop('alarm_peers')
            if case == 'corrupt':
                data['alarm_peers'] = dict(peers, key='invalid')
            row.data = data
        engine().dispose()
    box = LEFT if case == 'left-due' else RIGHT
    when = 180 + ((b-a).total_seconds() if case == 'right-due' else 0)
    after = _read(wid, observe, when, (5, box, .91))
    if case == 'right-still-fresh':
        # A's deadline cannot trigger B. Seeing B again must not postpone B's
        # own reminder to the next 180-second window either.
        assert after == first
        after = _read(wid, observe, 195, (6, RIGHT, .92))
    assert first.items() <= after.items()
    (signal, task), = after.items() - first.items()
    assert _original(client, url, task, signal) == _media(6 if case == 'right-still-fresh' else 5)


@pytest.mark.parametrize('head,return_score', [(LEFT, .97), (LEFT, .78), (RIGHT, .78)],
                         ids=['preview-strongest', 'preview-weaker', 'other-weaker'])
def test_returning_independent_alarm_gets_new_original_without_repeating_survivor(
        client, station, watch, head, return_score):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .96 if head == LEFT else .80),
                  (2, RIGHT, .79 if head == LEFT else .98))
    assert len(set(first.values())) == 2
    assert _read(wid, observe, 35, (3, RIGHT, .84)) == first
    # The camera preview can still be the first left photo. Only the right
    # position has actually been present in every intervening read.
    after = _read(wid, observe, 70, (4, LEFT, return_score), (5, RIGHT, .90))
    assert len(after) == 3 and first.items() <= after.items()
    (signal, task), = after.items() - first.items()
    assert task not in first.values()
    assert _original(client, url, task, signal) == _media(4)
    assert _read(wid, observe, 105, (6, LEFT, .79), (7, RIGHT, .98)) == after
    # The new left receipt must not postpone the original right reminder.
    due = _read(wid, observe, 185, (8, LEFT, .96), (9, RIGHT, .79))
    (signal, task), = due.items() - after.items()
    assert _original(client, url, task, signal) == _media(9)


def test_new_local_alarm_inside_vanished_wide_preview_reaches_operator(
        client, station, watch):  # noqa: F811
    from tests.test_fire_wide_position import SMALL_LEFT
    wid, url, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .96), (2, RIGHT, .91))
    assert len(first) == 2
    assert _read(wid, observe, 35, (3, RIGHT, .94)) == first
    # The old wide left preview is no longer visible. A smaller primary
    # inside it is separate from the only position that actually persisted.
    after = _read(wid, observe, 70, (4, SMALL_LEFT, .90), (5, RIGHT, .91))
    assert len(after) == 3 and first.items() <= after.items()
    (signal, task), = after.items() - first.items()
    assert _original(client, url, task, signal) == _media(4)
    assert _read(wid, observe, 105, (6, SMALL_LEFT, .79), (7, RIGHT, .98)) == after
    due = _read(wid, observe, 185, (8, SMALL_LEFT, .96), (9, RIGHT, .79))
    (signal, task), = due.items() - after.items()
    assert _original(client, url, task, signal) == _media(9)


@pytest.mark.parametrize('survivor', [True, False])
def test_returning_preview_requires_new_bytes_even_when_only_it_returns(
        client, station, watch, survivor):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, LEFT, .96), (2, RIGHT, .79))
    assert _read(wid, observe, 35, (3, RIGHT, .84)) == first
    # A replay of the original left JPEG cannot revive its old track.
    extra = [(4, RIGHT, .91)] if survivor else []
    assert _read(wid, observe, 70, (1, LEFT, .96), *extra) == first
    after = _read(wid, observe, 105, (5, LEFT, .92))
    (signal, task), = after.items() - first.items()
    assert task not in first.values()
    assert _original(client, url, task, signal) == _media(5)
    assert _read(wid, observe, 140, (6, LEFT, .94)) == after


def test_returning_preview_needs_a_verified_independent_survivor():
    from generic_agents import fire_batch_locations as areas
    from tests.test_fire_wide_position import SMALL_LEFT
    stamp = datetime.fromisoformat("2026-01-01T10:00:00+08:00")
    last = dict(signal='primary', at=stamp.isoformat(), box=SMALL_LEFT, alarm=True)
    left = dict(alarm=True, category='alert', follow_up_box=SMALL_LEFT)
    right = dict(left, follow_up_box=SMALL_RIGHT)
    for shared in [False, True]:
        data = dict(sent=last)
        known = []
        areas.delivered(known, 0, {0:[SMALL_RIGHT]} if shared else {}, left, stamp, 'primary')
        if not shared:
            areas.delivered(known, 1, {}, right, stamp, 'second')
        areas.remember(data, known, 'camera')
        # The right mark on a common original preserves the left as well.
        visible = areas.visible(data, last, [right], stamp + timedelta(seconds=35), 180, 'camera')
        areas.remember(data, visible, 'camera')
        assert len(visible) == (2 if shared else 1)
        now = stamp + timedelta(seconds=70)
        assert areas.returning_preview(data, last, left, 'camera', now, 180) is (not shared)
        assert not areas.returning_preview(data, last, left, 'other camera', now, 180)
        assert not areas.returning_preview(data, last, right, 'camera', now, 180)
        for changes in [dict(observation_issue='frozen'), dict(observation_issue='stale'),
                        dict(signal_missing=True), dict(view_changed=True), dict(adjacent={}, view_stable=False)]:
            assert not areas.returning_preview(data, last, {**left, **changes}, 'camera', now, 180)


def test_resizing_requires_an_unexpired_independent_position_and_clear_view():
    from generic_agents import fire_batch_locations as areas
    from tests.test_fire_wide_position import SMALL_LEFT
    stamp = datetime.fromisoformat('2026-01-01T10:00:00+08:00')
    last = dict(signal='preview', at=stamp.isoformat(), box=LEFT, alarm=True)
    result = dict(alarm=True, category='alert', follow_up_box=SMALL_LEFT, visibility='detail')
    survivor = dict(at=stamp.isoformat(), box=RIGHT)
    data = dict(sent=last)

    def returns(marker='camera', elapsed=70, **changes):
        now = stamp + timedelta(seconds=elapsed)
        return areas.returning_preview(data, last, {**result, **changes}, marker, now, 180)

    assert not returns()
    areas.remember(data, [last, survivor], 'camera')
    assert not returns()  # Still visible. Changing size cannot rearm the alert.
    areas.remember(data, [survivor], 'camera')
    assert returns()
    assert not returns('replaced grant')
    for seconds in (-1, 0, 180, 181):
        assert not returns(elapsed=seconds)
    for issue in ('low_detail', 'frozen', 'stale'):
        assert not returns(observation_issue=issue)
    for visibility in ('limited', 'unknown'):
        assert not returns(visibility=visibility)
    assert not returns(view_changed=True)
    assert not returns(signal_missing=True)
    assert not returns(adjacent={}, view_stable=False)
    assert not returns(follow_up_box=[.19, .20, .56, .60])  # touches the survivor
    data['alarm_peers']['key'] = 'corrupt'
    assert not returns()
    for change in (dict(at='bad'), dict(box=None), dict(photo='preview'),
                   dict(box=[.33, .22, .49, .43])):  # survivor overlaps the old wide area
        areas.remember(data, [{**survivor, **change}], 'camera')
        assert not returns()


def test_retry_one_interrupted_photo_within_the_same_read(client, station, watch, monkeypatch):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    save = evidence.save_evidence
    interrupted = False

    def save_interrupted(db, p, content, *args, **kwargs):
        nonlocal interrupted
        if content == _media(2) and not interrupted:
            interrupted = True
            raise InterruptedError('interrupted image write')
        return save(db, p, content, *args, **kwargs)

    monkeypatch.setattr(evidence, 'save_evidence', save_interrupted)
    first = _read(wid, observe, 0, (1, LEFT, .97), (2, RIGHT, .85))
    assert interrupted
    assert len(first) == 2
    assert {_original(client, url, task, key) for key, task in first.items()} == {_media(1), _media(2)}


@pytest.mark.parametrize('failure', [InterruptedError, BlockingIOError, TimeoutError])
def test_single_first_alarm_retries_only_its_original(client, station, watch, monkeypatch, failure):  # noqa: F811
    from hashlib import sha256
    from generic_agents.models import Evidence

    wid, url, current, _, _ = station
    observe, _ = watch
    original = _media(2)
    save = evidence.save_evidence
    attempts = []

    def interrupt(db, p, content, *args, **kwargs):
        attempts.append(content)
        if len(attempts) == 1:
            if failure is TimeoutError:
                # The bytes and the evidence row already exist at failure.
                save(db, p, content, *args, **kwargs)
                db.flush()
            raise failure('temporary write failure')
        return save(db, p, content, *args, **kwargs)

    monkeypatch.setattr(evidence, 'save_evidence', interrupt)
    first = _read(wid, observe, 0, (2, RIGHT, .85))
    assert attempts == [original, original]
    (signal, task), = first.items()
    assert current()['latest']['signal'] == signal
    assert _original(client, url, task, signal) == original
    with Session(engine()) as db:
        photo, = db.scalars(select(Evidence.id).filter_by(
            workspace_id=wid, sha256=sha256(original).hexdigest())).all()
        assert db.scalars(select(Audit.object_id).filter_by(
            workspace_id=wid, object_id=photo, action='evidence.upload')).all() == [photo]
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, action='industry.video.interrupted'))


@pytest.mark.parametrize('issue,expected', [
    ('revoked', 1), ('expired', 1), ('stale', 1), ('denied', 1), ('invalid', 1), ('unavailable', 2),
])
def test_alarm_retry_rechecks_ticket_and_stops_on_failure(station, monkeypatch, issue, expected):  # noqa: F811
    from fastapi import HTTPException
    from generic_agents import industry_video_worker as worker

    wid, _, _, _, _ = station
    calls = []
    checks = []
    guard = worker.guard

    def ticket(db, p, identity):
        checks.append(identity)
        if calls and issue == 'revoked':
            raise HTTPException(403)
        return guard(db, p, identity)

    def fail(db, p, content, *args, **kwargs):
        calls.append(content)
        if issue in ('denied', 'invalid'):
            raise HTTPException(403 if issue == 'denied' else 415)
        if issue == 'expired':
            late = worker.media_monitor.clock(db) + timedelta(minutes=5)
            monkeypatch.setattr(worker.media_monitor, 'clock', lambda db: late)
        if issue == 'stale':
            late = worker.now() + timedelta(days=2)
            monkeypatch.setattr(worker, 'now', lambda: late)
        raise InterruptedError('temporary write failure')

    monkeypatch.setattr(worker, 'guard', ticket)
    monkeypatch.setattr(evidence, 'save_evidence', fail)
    assert worker.watch_once(wid)
    engine().dispose()
    assert len(calls) == expected
    if issue == 'revoked':
        assert len(checks) >= 2 and len(set(checks)) == 1
    assert not alarms(wid)
    with Session(engine()) as db:
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, action='industry.video.frame'))
        blocked, = db.scalars(select(Audit).filter_by(
            workspace_id=wid, action='industry.video.interrupted')).all()
        assert blocked.data['stage'] == 'save'
        assert blocked.data['error'] == ('InterruptedError' if issue == 'unavailable' else 'HTTPException')


def test_small_dominant_plume_surviving_a_pair_keeps_its_deadline(station, watch):  # noqa: F811
    wid, _, _, _, _ = station
    observe, _ = watch
    first = _read(wid, observe, 0, (1, SMALL_RIGHT, .96), (2, LEFT, .82))
    assert len(first) == 2
    for elapsed, serial in [(35, 3), (70, 4)]:
        assert _read(wid, observe, elapsed, (serial, SMALL_RIGHT, .88)) == first
    assert len(_read(wid, observe, 185, (5, SMALL_RIGHT, .88))) == 3


def test_an_earlier_photo_at_another_position_keeps_both_facts(station, watch, monkeypatch):  # noqa: F811
    """A worker may claim the newer photograph before the earlier one."""
    from generic_agents.models import Job, Observation
    from tests import test_fire_wide_position as camera

    wid, url, current, _, _ = station
    observe, _ = watch
    process = camera.process

    def newer_first(workspace):
        with Session(engine()) as db, db.begin():
            first, second = db.scalars(select(Observation).filter_by(
                workspace_id=wid).order_by(Observation.observed_at)).all()
            assert first.observed_at < second.observed_at
            job = db.scalar(select(Job).filter_by(
                workspace_id=wid, kind='process_observation', idempotency_key='extract:'+second.id))
            job.available_at -= timedelta(seconds=10)
            newer = second.id
        process(workspace)
        assert set(alarms(wid)) == {newer}

    monkeypatch.setattr(camera, 'process', newer_first)
    tasks = _read(wid, observe, 0, (1, LEFT, .91), (2, RIGHT, .81))
    assert len(set(tasks.values())) == 2
    duty = current.staff
    rows = _ok(duty.get(url+'/alerts'))['items']
    assert len(rows) == 2
    separate = [r for r in rows if '单独核查' in r['title']]
    assert len(separate) == 1, [r['title'] for r in rows]
    earlier, = separate
    root = url+'/tasks/'+earlier['id']
    note = _ok(duty.get(root))['incident_evidence']['location_notice']
    assert '较早' in note and '另一处' in note
    original, = [s for s,task in tasks.items() if task == earlier['id']]
    assert _original(duty, url, earlier['id'], original) == _media(1)
