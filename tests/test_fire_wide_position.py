"""A new primary alarm in the same view must reach its own operator."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker, media_monitor, models
from generic_agents.db import engine
from generic_agents.industry_worker import process_workspace
from generic_agents.smoke_detector import _broad
from tests.test_fire_continuity import alarms
from tests.test_fire_review import _media
from tests.test_industry_tasks import _post
from tests.test_industry_video import process, station  # noqa: F401
from tests.test_setup_trial import _ok

LEFT = [.03, .20, .43, .60]
RIGHT = [.56, .20, .96, .60]
SMALL_LEFT = [.18, .30, .27, .41]
SMALL_RIGHT = [.73, .30, .83, .41]


@pytest.fixture
def watch(station, monkeypatch):  # noqa: F811
    wid, _, current, _, _ = station

    class Clock(datetime):
        elapsed = 0

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=cls.elapsed)

    monkeypatch.setattr(models, 'datetime', Clock)
    monkeypatch.setattr(media_monitor, 'clock', lambda db: models.now())

    def observe(elapsed, *shots):
        Clock.elapsed = elapsed
        pictures = [_media(serial) for serial, _, _ in shots]
        predictions = [dict(smoke_probability=score, secondary_score=.9, alarm=True, follow_up=True,
                            box=box, follow_up_box=box, category='broad' if _broad(box) else 'alert',
                            reason='疑似烟雾') for _, box, score in shots]
        monkeypatch.setattr(worker, 'capture', lambda *args: [(models.now(), pic) for pic in pictures])
        monkeypatch.setattr(worker, 'infer', lambda *args: predictions)
        assert worker.watch_once(wid)
        latest = current()['latest']
        assert latest['alarm']
        if latest.get('signal'):
            # The PostgreSQL job scheduler is independent of the capture clock.
            with Session(engine()) as db, db.begin():
                db.execute(update(models.Job).filter_by(workspace_id=wid, status='queued',
                    kind='process_observation').values(available_at=func.clock_timestamp()))
            process(wid)
        return latest.get('signal')

    return observe, Clock


def test_new_wide_alarm_after_acceptance_has_own_photo_deadline_and_escalation(client, station, watch):  # noqa: F811
    wid, url, current, _, _ = station
    observe, clock = watch
    first = observe(0, (1, LEFT, .81))
    a = alarms(wid)[first]
    path = url + '/tasks/' + a
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    signed = _post(duty, path, _ok(duty.get(path)), 'accept')
    assert signed['status'] == 'in_progress'
    engine().dispose()

    second = observe(35, (2, RIGHT, .81))
    assert second and second != first, 'A separate primary alarm was dropped in the reminder interval'
    b = alarms(wid)[second]
    assert b != a
    other = url + '/tasks/' + b
    engine().dispose()
    assert duty.get(path + '/frames/' + first).content == _media(1)
    assert duty.get(other + '/frames/' + second).content == _media(2)
    pending, = _ok(duty.get(url + '/alerts'))['items']
    assert pending['id'] == b and pending['can_handle'] and pending['alert']['waiting']
    assert pending['title'].startswith('单独核查 · 疑似烟雾')
    assert '另一处' in _ok(duty.get(other))['incident_evidence']['location_notice']
    assert not pending['alert']['escalated']
    assert datetime.fromisoformat(pending['alert']['deadline_at']) == (
        datetime.fromisoformat(pending['alert']['started_at']) + timedelta(minutes=2))

    # Changing image bytes and slightly shifting a large box is still a repeat.
    assert observe(70, (3, [.55, .21, .95, .61], .89)) is None
    assert alarms(wid) == {first: a, second: b}
    clock.elapsed = 165
    process_workspace(wid)
    engine().dispose()
    process_workspace(wid)
    alert, = _ok(client.get(url + '/alerts'))['items']
    assert alert['id'] == b and alert['alert']['escalated']
    assert _ok(duty.get(path))['status'] == 'in_progress'
    with Session(engine()) as db:
        assert db.scalars(select(models.Audit.object_id).filter_by(
            workspace_id=wid, action='industry.alert.escalated')).all() == [b]


@pytest.mark.parametrize('old,new', [(LEFT, RIGHT), (LEFT, SMALL_RIGHT), (SMALL_LEFT, RIGHT)],
                         ids=['wide-to-wide', 'wide-to-small', 'small-to-wide'])
def test_disjoint_alarm_outranks_higher_score_at_previous_location(client, station, watch, old, new):  # noqa: F811
    wid, url, _, _, _ = station
    observe, _ = watch
    first = observe(0, (1, old, .84))
    # Both images are fresh. Byte deduplication alone cannot make this choice.
    second = observe(35, (2, old, .97), (3, new, .79))
    assert second and first != second
    tasks = alarms(wid)
    assert tasks[first] != tasks[second]
    assert client.get(url + '/tasks/' + tasks[second] + '/frames/' + second).content == _media(3)


def test_upgrade_recovers_position_from_previously_published_frame(client, station, watch):  # noqa: F811
    from generic_agents.industry_video import IndustryVideoWatch
    wid, url, _, _, _ = station
    observe, _ = watch
    first = observe(0, (1, LEFT, .81))
    with Session(engine()) as db, db.begin():
        row = db.scalars(select(IndustryVideoWatch).filter_by(workspace_id=wid, enabled=True)).one()
        sent = dict(row.data['sent'])
        assert sent.pop('box') == LEFT
        row.data = {**row.data, 'sent': sent}
    engine().dispose()
    second = observe(30, (2, LEFT, .95), (3, RIGHT, .81))
    assert second and second != first
    task = alarms(wid)[second]
    assert client.get(url + '/tasks/' + task + '/frames/' + second).content == _media(3)


def test_position_never_uses_a_second_detector_or_missing_image():
    last = dict(alarm=True, box=LEFT)
    alarm = dict(alarm=True, category='broad', follow_up_box=RIGHT, secondary_box=RIGHT)
    assert worker._new_location(last, alarm)
    for changes in [dict(alarm=False), dict(category='weak'), dict(follow_up_box=None),
                    dict(follow_up_box=[0, 2, 3, 4]), dict(signal_missing=True),
                    dict(follow_up_box=LEFT), dict(follow_up_box=[.36, .2, .86, .64])]:
        assert not worker._new_location(last, {**alarm, **changes})


@pytest.mark.parametrize('start_wide', [False, True])
def test_area_threshold_jitter_keeps_first_deadline_and_new_location(
        client, station, watch, start_wide):  # noqa: F811
    wid, url, current, _, _ = station
    observe, _ = watch
    compact, wide = [.10, .10, .48, .49], [.10, .10, .49, .49]
    assert not _broad(compact) and _broad(wide)
    a, b = (wide, compact) if start_wide else (compact, wide)
    first = observe(0, (1, a, .96))
    task = alarms(wid)[first]
    path = url + '/tasks/' + task
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    assert _post(duty, path, _ok(duty.get(path)), 'accept')['status'] == 'in_progress'
    for serial, (at, box) in enumerate([(15, a), (30, b), (45, a), (60, b), (75, b), (160, a)], 2):
        assert observe(at, (serial, box, .96)) is None
    assert alarms(wid) == {first: task}
    with Session(engine()) as db:
        row = db.scalar(select(worker.Watch).filter_by(workspace_id=wid))
        # No compact-plume proof may be carried through the wide photo.
        assert not (row.data.get('plume') or {}).get('last')
    reminder = observe(185, (8, b, .96))
    assert reminder and reminder != first
    assert observe(205, (9, a, .96)) is None
    other = observe(225, (10, b, .96), (11, RIGHT, .81))
    linked = alarms(wid)
    assert set(linked) == {first, reminder, other}
    assert linked[other] not in (task, linked[reminder])
    assert client.get(url + '/tasks/' + linked[other] + '/frames/' + other).content == _media(11)


def test_area_reminder_requires_an_active_nearly_identical_primary():
    repeat = worker.locations.boundary_repeat
    now = models.now()
    last = dict(box=[.1, .1, .48, .49], at=now.isoformat(), signal='a', alarm=True)
    data = dict(latest=dict(alarm=True))
    wide = dict(alarm=True, category='broad', follow_up_box=[.1, .1, .49, .49], secondary_score=.9)
    stamp = now + timedelta(seconds=10)
    assert repeat(data, last, [wide], stamp, 180)
    assert not repeat(data, last, [wide], now + timedelta(seconds=180), 180)
    assert not repeat(dict(latest=dict(alarm=False)), last, [wide], stamp, 180)
    for change in (dict(follow_up_box=LEFT), dict(follow_up_box=RIGHT), dict(secondary_score=None),
                   dict(observation_issue='frozen'), dict(signal_missing=True), dict(view_changed=True),
                   dict(alarm=False), dict(view_stable=False)):
        assert not repeat(data, last, [wide, {**wide, **change}], stamp, 180)


def test_two_still_visible_wide_positions_do_not_alternate_new_alarms(station, watch):  # noqa: F811
    wid, _, _, _, _ = station
    observe, _ = watch
    first = observe(0, (1, LEFT, .81))
    second = observe(35, (2, LEFT, .92), (3, RIGHT, .82))
    assert first and second and second != first
    engine().dispose()
    assert observe(70, (4, RIGHT, .80), (5, LEFT, .94)) is None
    assert observe(105, (6, LEFT, .93), (7, RIGHT, .94)) is None
    assert len(alarms(wid)) == 2
    # The old pair cannot hide a third location.
    third = observe(140, (8, LEFT, .91), (9, RIGHT, .92), (10, [.35, .72, .45, .82], .75))
    assert third and third not in {first, second}
    assert len(alarms(wid)) == 3
