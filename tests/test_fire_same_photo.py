"""Independent smoke locations in a single exposure, with a single alarm receipt."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import os

import pytest
from sqlalchemy import func, update
from sqlalchemy.orm import Session

from generic_agents import fire_alarm_areas as areas, industry_video_worker as worker, models
from generic_agents.db import engine
from tests.test_fire_alarm_areas import inputs, item, reading
from tests.test_fire_batch_locations import _original, _read
from tests.test_fire_continuity import alarms
from tests.test_fire_review import _media
from tests.test_fire_wide_position import SMALL_LEFT as A, SMALL_RIGHT as B, watch  # noqa: F401
from tests.test_industry_tasks import _post
from tests.test_industry_video import process, station  # noqa: F401
from tests.test_setup_trial import _ok

C = [.39, .67, .45, .73]


def shot(lead, *others, score=.93, cue=None):
    return reading(smoke_probability=score, box=lead, follow_up_box=lead, visibility='detail',
                   secondary_box=cue, other_primary=[dict(box=b, score=.72-i*.02) for i,b in enumerate(others)])


def expected(*boxes):
    return [dict(kind='primary',box=b) for b in boxes]


def test_bound_regions_hide_corrupted_positions_and_do_not_duplicate_auxiliary():
    camera, grant, signal, photo = inputs()
    stamp = datetime.now(timezone.utc)
    receipt = dict(image=photo.id, sha=photo.sha256)
    for extra, want in [(B, expected(A,B)), (C, [*expected(A,B),dict(kind='secondary',box=C)])]:
        record = areas.capture(camera,grant,signal,photo,shot(A,B,cue=extra),stamp)
        video = dict(record, alarm_grant=grant.id, category='alert', watch=camera.id, box=A, secondary=.92)
        assert areas.checked(camera,grant,signal,receipt,video) == want
        for bad in ([], [dict(score=.88,box=C)], [dict(score=.33,box=B)]):
            assert not areas.checked(camera,grant,signal,receipt,{**video,'other_primary':bad})
        assert not areas.checked(camera,grant,signal,{**receipt,'sha':'wrong'},video)
        assert not areas.checked(camera,grant,signal,receipt,{k:v for k,v in video.items() if k!='other_primary'})
    for bad in (None, {}, [None], [dict(score=True,box=B)], [dict(score=.29,box=B)],
                [dict(score=.99,box=B)], [dict(score=.88,box=A)], [dict(score=.87,box=[1,1,2,3])]):
        record = areas.capture(camera,grant,signal,photo,{**shot(A), 'other_primary':bad},stamp)
        assert record.get('alarm_areas') == [A] and not record.get('other_primary')


@pytest.fixture
def observe(station, watch, monkeypatch):  # noqa: F811
    wid, _, current, _, _ = station
    _, clock = watch

    def run(elapsed, *photos):
        clock.elapsed = elapsed
        monkeypatch.setattr(worker, 'capture', lambda *args: [(models.now(), _media(i)) for i, _ in photos])
        monkeypatch.setattr(worker, 'infer', lambda *args: [row for _,row in photos])
        assert worker.watch_once(wid)
        assert not current()['issue']
        if current()['latest'].get('signal'):
            with Session(engine()) as db, db.begin():
                db.execute(update(models.Job).filter_by(workspace_id=wid, status='queued',
                    kind='process_observation').values(available_at=func.clock_timestamp()))
            process(wid)

    return lambda t, *pics: _read(wid,run,t,*pics)


def test_one_receipt_keeps_the_new_area_and_does_not_restart_when_scores_swap(
        client, station, observe):  # noqa: F811
    wid, url, current, stop, _ = station
    first = observe(0, (1, shot(A, score=.98)), (2, shot(A,B)))
    (signal, task), = first.items()
    assert _original(client,url,task,signal) == _media(2)
    path = url+'/tasks/'+task
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    assert item(duty,path,signal)['smoke_regions'] == expected(A,B)
    _post(duty,path,_ok(duty.get(path)),'accept')
    engine().dispose()
    assert observe(35, (3, shot(B,A))) == first
    assert observe(70, (4, shot(B))) == first
    assert len(alarms(wid)) == 1
    _ok(stop('stop'))
    assert 'smoke_regions' not in item(duty,path,signal)


def test_new_marks_alone_cannot_dispatch_but_a_new_independent_peak_can(
        client, station, observe):  # noqa: F811
    _, url, current, _, _ = station
    first = observe(0,(1,shot(A)))
    (key, task), = first.items()
    path = url+'/tasks/'+task
    duty = client if _ok(client.get(path))['can_handle'] else current.staff
    _post(duty,path,_ok(duty.get(path)),'accept')
    assert observe(35,(2,shot(A,cue=B))) == first
    assert observe(70,(3,shot(A,B))) == first
    assert observe(105,(4,shot(A,B,C))) == first
    pair = observe(140,(5,shot(B,A)))
    assert len(pair) == len(set(pair.values())) == 2
    (other, second), = pair.items()-first.items()
    assert _original(duty,url,second,other) == _media(5)
    assert item(duty,url+'/tasks/'+second,other)['smoke_regions'] == expected(B,A)
    assert item(duty,path,key)['smoke_regions'] == expected(A)
    assert observe(175,(6,shot(B,A,C))) == pair
    assert len(observe(210,(7,shot(C,B,A)))) == 3


@pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Private historical replay')
def test_both_real_camera_regions_with_one_inference_on_cpu_and_accelerator(monkeypatch):
    from generic_agents.fire_inference_worker import close_workers
    from generic_agents.industry_video_inference import infer, runtime, _PINS
    from generic_agents.smoke_sequence import _aligned
    photo = Path(os.environ['GA_FIRE_RESEARCH'])/'远近烟羽同屏-1219/archive'/(
        '8e7affb0703677805b75e4096c3ad0540811f201a6424a49464b44c9cea5ba7d/0.jpg')
    raw = photo.read_bytes()
    assert sha256(raw).hexdigest() == '382749c7ba7e0b7f2e387dd65c1efa2d377d5b84619d3d26cd6b5ef5301346e0'
    batch = [(datetime.fromtimestamp(1711011075, timezone.utc),raw)]
    context = dict(scope_id='archive',source_id='paired',view_id='still',threshold=.5)
    references = [[.93095355,.38518875,.94505045,.40445725],[.51330105,.43391205,.53643095,.49015795]]
    try:
        for provider in ('cpu','coreml'):
            monkeypatch.setenv('GA_SMOKE_PROVIDER',provider)
            config = runtime()[2]
            row, = infer(batch, context, [config[k] for k in _PINS])
            assert row['alarm'] and not row.get('compute_recovered')
            other, = row['other_primary']
            assert .5 <= other['score'] <= row['smoke_probability']
            for truth in references:
                assert sum(_aligned(b, truth, .5) for b in (row['box'],other['box'])) == 1
    finally:
        close_workers()


def test_a_second_photo_of_an_already_marked_plume_and_short_dropout_do_not_duplicate(
        client, station, observe):  # noqa: F811
    _, url, _, _, _ = station
    first = observe(0, (1,shot(A,B)), (2,shot(B,score=.99)))
    (signal, task), = first.items()
    assert _original(client,url,task,signal) == _media(1)
    assert observe(35, (3,shot(A))) == first
    engine().dispose()
    assert observe(70, (4,shot(B,A))) == first
    assert observe(105, (5,shot(B))) == first
    assert observe(140, (6,shot(A,B))) == first
    assert len(observe(185, (7,shot(A,B)))) == 2
