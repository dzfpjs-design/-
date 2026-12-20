"""A duplicate camera frame must not cost a second primary fire its own receipt."""

from collections import OrderedDict
from datetime import timedelta
from threading import Lock

import pytest

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Job, now
from sqlalchemy import update, func
from sqlalchemy.orm import Session
from generic_agents.worker import process_once
from tests.test_fire_batch_locations import _original, _read
from tests.test_fire_continuity import alarms
from tests.test_fire_review import _media
from tests.test_fire_wide_position import LEFT, RIGHT, watch  # noqa: F401
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok
from tests.test_industry_tasks import _post


def frames(segment=False):
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    from generic_agents.fire_inference_worker import _score
    from generic_agents.smoke_detector import SmokeDetector

    image = np.random.default_rng(104).integers(
        30, 205, size=(360, 640, 3), dtype=np.uint8
    )
    left = cv2.imencode(".jpg", image)[1].tobytes()
    image[170:210, 430:480] = 230
    right = cv2.imencode(".jpg", image)[1].tobytes()
    detector = SmokeDetector.__new__(SmokeDetector)
    detector._lock = Lock()
    detector._history = OrderedDict()
    # Stub only the two network outputs. Decode, frame ordering, duplicate
    # detection, camera stability and classification run as in the worker.
    detector.primary = (
        lambda im: (0.79, RIGHT) if im[180:200, 440:460].mean() > 200 else (0.96, LEFT)
    )
    detector.secondary = lambda im: (0.9, detector.primary(im)[1])
    context = dict(scope_id="scope", source_id="source", view_id="view", threshold=0.5)
    if segment:
        context["_segment"] = dict(segment="sequence", batch=1)
    end = now()
    batch = [
        (end - timedelta(seconds=4 - i), photo)
        for i, photo in enumerate([left, left, left, right, right])
    ]
    results = _score(detector, batch, context)
    assert [r.get("observation_issue") for r in results] == [
        None,
        None,
        "frozen",
        None,
        None,
    ]
    assert not any(r.get("view_changed") for r in results)
    return batch, results


def check_receipts(client, setup, linked, images):
    wid, url, current, _, _ = setup
    assert len(set(linked.values())) == len(linked) == 2
    engine().dispose()
    assert {
        _original(client, url, task, signal) for signal, task in linked.items()
    } == images
    a, b = linked.values()
    path = url + "/tasks/" + a
    duty = client if _ok(client.get(path))["can_handle"] else current.staff
    assert {v["id"] for v in _ok(duty.get(url + "/alerts"))["items"]} == {a, b}
    assert _post(duty, path, _ok(duty.get(path)), "accept")["status"] == "in_progress"
    engine().dispose()
    process_workspace(wid)
    (pending,) = _ok(duty.get(url + "/alerts"))["items"]
    assert pending["id"] == b and pending["alert"]["waiting"]


def test_repeated_strongest_photo_does_not_hide_second_fire(
    client, station, watch, monkeypatch  # noqa: F811
):
    wid, _, current, _, _ = station
    watch[1].elapsed = 5
    batch, results = frames()
    monkeypatch.setattr(worker, "capture", lambda *a: batch)
    monkeypatch.setattr(worker, "infer", lambda *a: results)
    assert worker.watch_once(wid)
    assert current()["latest"]["camera_fault"] == "frozen"
    with Session(engine()) as db, db.begin():
        db.execute(
            update(Job)
            .filter_by(workspace_id=wid, status="queued", kind="process_observation")
            .values(available_at=func.clock_timestamp())
        )
    for _ in range(len(batch)):
        if not process_once(
            workspace_id=wid, kinds=["process_observation"], deliver=False
        ):
            break
        process_workspace(wid)
    check_receipts(client, station, alarms(wid), {image for _, image in batch})


def test_requested_read_retains_each_distinct_primary(client, station, watch):  # noqa: F811
    wid, _, _, change, _ = station
    observe, _ = watch
    _ok(change("check"))
    linked = _read(wid, observe, 0, (1, LEFT, 0.96), (2, RIGHT, 0.79))
    check_receipts(client, station, linked, {_media(1), _media(2)})


def test_continuous_recover_identical_original_only():
    from generic_agents import fire_batch_locations as locations

    batch, results = frames(segment=True)
    peak = worker._select_frame(
        None, None, batch, results, False, threshold=0.5, old=set()
    )
    assert peak == 2
    chosen, others = locations.select(batch, results, peak, [], set(), 0.5)
    assert chosen in (0, 1) and len(others) == 1 and others[0] in (3, 4)
    assert locations.select(batch[:3], results[:3], peak, [], set(), 0.5) == (peak, [])
    for changes in (
        dict(observation_issue="stale"),
        dict(smoke_probability=0.99),
        dict(follow_up_box=RIGHT),
        dict(view_stable=False, adjacent=True),
    ):
        changed = [{**r, **changes} if i < 2 else r for i, r in enumerate(results)]
        assert locations.select(batch, changed, peak, [], set(), 0.5) == (peak, [])
    changed = [
        (t, b"unrelated") if i < 2 else (t, jpeg) for i, (t, jpeg) in enumerate(batch)
    ]
    assert locations.select(changed, results, peak, [], set(), 0.5) == (peak, [])


def test_manual_primary_guide_only_after_separate_delivery():
    from generic_agents import fire_alarm_areas as areas
    from tests.test_fire_alarm_areas import reading, inputs

    camera, grant, signal, photo = inputs()
    camera.data = {**camera.data, "requested": True}
    stamp = now()
    main = [0.1, 0.25, 0.15, 0.3]
    result = reading(
        category="alert",
        box=main,
        follow_up_box=main,
        secondary_box=[0.65, 0.21, 0.72, 0.31],
        secondary_score=0.99,
    )
    args = (camera, grant, signal, photo, result, stamp)
    assert areas.capture(*args) == {}
    marks = areas.capture(*args, multiple=True)
    assert marks["alarm_areas"] == [main] and "other_primary" not in marks
    camera.data = {
        **camera.data,
        "sampling": dict(until=(stamp + timedelta(seconds=5)).isoformat()),
    }
    assert areas.capture(*args, multiple=True) == {}
