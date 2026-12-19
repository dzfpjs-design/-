"""Operator photos and task supplements must not consume the autonomous hint interval."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video, media_monitor, models
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_worker import process_workspace
from tests.test_fire_continuous_watch import picture, start
from tests.test_fire_hint_priority import _hint_images, _prediction, _raise_blocked
from tests.test_fire_obscured_evidence import locate, quiet
from tests.test_fire_review import _endpoint
from tests.test_fire_stream_recheck import _queue, _ready
from tests.test_industry_observation import _ingest
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def weak():
    return _prediction(smoke_probability=.23, secondary_score=.08, secondary_box=None)


@pytest.mark.parametrize('supplement', [False, True], ids=['operator', 'located-task'])
@pytest.mark.parametrize('prior', [False, True], ids=['first-weak', 'upgrade'])
def test_independent_hint_after_quiet_capture(client, station, monkeypatch, supplement, prior):
    wid, current, _ = start(client, station)
    url, sensor = station[1], station[4]
    path = _endpoint(url, current)
    expected = []
    saved = {}
    images = {color: picture(color)[0][1] for color in ('gold', 'gray', 'blue', 'green', 'red')}
    scores = dict(zip(images.values(), (weak(), quiet(), weak(),
        _prediction(follow_up=True, category='persistent', support_count=2,
                    follow_up_box=weak()['box']),
        _prediction(smoke_probability=.84, alarm=True, follow_up=True, category='alert',
                    support_count=1, follow_up_box=weak()['box'])), strict=True))

    def stream(gateway, channel, deadline, validate, submit):
        def send(color):
            validate()
            photo = (models.now(), images[color])
            submit([photo])
            latest = current()['latest']
            assert datetime.fromisoformat(latest['at']) == photo[0]
            assert latest['alarm'] == (color == 'red')
            if color == 'blue' and prior:
                assert not latest.get('signal'), 'The previous autonomous reminder still applies'
            else:
                saved[color] = latest['signal']
            return photo

        if prior:
            send('gold')
            expected.append(images['gold'])
        if supplement:
            _ingest(client, sensor, {'smoke_concentration': 87})
            process_workspace(wid)
            task, = _ok(client.get(url+'/tasks'))['items']
            locate(client, url+'/tasks/'+task['id'])
        else:
            _queue(client, station)
        manual = send('gray')
        following = send('blue')
        assert timedelta(0) < following[0]-manual[0] < timedelta(seconds=10)
        if prior:
            send('green')
            expected.insert(0, images['green'])
        else:
            expected.append(images['blue'])
        send('red')
        if supplement:
            assert current()['supplement']['task_id'] == task['id']
        else:
            _ready(client, url, current, manual, False)

    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'read_segment', stream)
    monkeypatch.setattr(video, 'infer', lambda batch, *args: [dict(scores[jpeg]) for _, jpeg in batch])
    assert video.watch_once(wid)
    assert len(set(saved.values())) == len(saved)
    for _ in saved:
        process(wid)
    assert _hint_images(client, path, current) == expected
    assert current()['frame']['signal'] == saved['red']
    with Session(engine()) as db:
        frame = db.scalar(select(FireFrame).filter_by(workspace_id=wid, signal=saved['gray']))
        assert frame and not frame.data.get('hint')
        assert frame.task_id == (current()['supplement']['task_id'] if supplement else None)
        camera_alarms = db.scalars(select(IndustryAlarm.signal_id).where(
            IndustryAlarm.workspace_id == wid, IndustryAlarm.signal_id.in_(list(saved.values())))).all()
        assert camera_alarms == [saved['red']]
    if not supplement:
        _ready(client, url, current, (frame.observed, images['gray']), False)


def test_poll_recheck_does_not_extend_or_erase_the_previous_hint_interval(client, station, monkeypatch):
    wid, url, current, change, _ = station
    path = _endpoint(url, current)
    origin = models.now() + timedelta(seconds=2)

    class Clock(datetime):
        stamp = origin

        @classmethod
        def now(cls, tz=None):
            return cls.stamp.astimezone(tz) if tz else cls.stamp.astimezone().replace(tzinfo=None)

    monkeypatch.setattr(models, 'datetime', Clock)
    monkeypatch.setattr(media_monitor, 'clock', lambda db: models.now())
    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    retained = []
    for elapsed, color in [(0, 'gold'), (90, 'gray'), (145, 'blue'), (181, 'green')]:
        Clock.stamp = origin + timedelta(seconds=elapsed)
        if color == 'gray':
            _ok(change('check'))
        photo = picture(color)
        monkeypatch.setattr(video, 'capture', lambda *args: photo)
        monkeypatch.setattr(video, 'infer', lambda *args: [quiet() if color == 'gray' else weak()])
        assert video.watch_once(wid)
        latest = current()['latest']
        assert datetime.fromisoformat(latest['at']) == Clock.stamp
        if color == 'blue':
            assert not latest.get('signal')
            continue
        assert latest.get('signal')
        if color != 'gray':
            retained.insert(0, photo[0][1])
        with Session(engine()) as db, db.begin():
            db.execute(update(models.Job).filter_by(workspace_id=wid, kind='process_observation',
                status='queued').values(available_at=func.clock_timestamp()))
        process(wid)
    assert _hint_images(client, path, current) == retained
    assert _ok(client.get(url+'/alerts'))['total'] == 0


def test_live_recheck_does_not_consume_first_temporal_hint(client, station, monkeypatch):
    from hashlib import sha256
    from time import sleep
    from generic_agents.fire_media_clock import Capture

    wid, current, _ = start(client, station)
    url = station[1]
    path = _endpoint(url, current)
    images = [picture(color)[0][1] for color in ('gold', 'gray', 'blue', 'green')]
    samples = []
    area = [.4, .1, .5, .2]

    def stream(gateway, channel, deadline, validate, submit):
        origin = models.now()
        for i, offset in enumerate((0, 2, 2.5, 3)):
            if i == 1:
                _queue(client, station)
            stamp = origin + timedelta(seconds=offset)
            sleep(max(0., (stamp-models.now()).total_seconds()) + .01)
            validate()
            samples.append((stamp, images[i]))
            batch = Capture()
            batch.append(samples[-1])
            batch.media = [(round(offset*1_000_000), 1+round(offset*10))]
            submit(batch)
            if i == 1:
                _ready(client, url, current, samples[1], False)
            if i == 2:
                assert current()['latest'].get('signal'), 'First autonomous match was suppressed'
            if i == 3:
                assert not current()['latest'].get('signal'), 'A later match bypassed the reminder interval'

    def infer(batch, *args):
        result = _prediction(smoke_probability=.25)
        if len(samples) > 1:
            result['temporal_review'] = dict(earlier=samples[0][0].isoformat(),
                prior_sha=sha256(images[0]).hexdigest(), box=area, kind='secondary')
        return [result]

    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'read_segment', stream)
    monkeypatch.setattr(video, 'infer', infer)
    assert video.watch_once(wid)
    for _ in range(3):
        process(wid)
    assert _hint_images(client, path, current) == [images[2], images[0]]
    newer, older = _ok(client.get(path+'?view=hints'))['frames']
    assert newer['interval_ms'] == 2500 and newer['area'] == area and 'earlier' not in older
    _ready(client, url, current, samples[1], False)
    assert _ok(client.get(url+'/alerts'))['total'] == 0
