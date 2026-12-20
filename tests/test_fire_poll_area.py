"""A poll can add an original to a pending case, never silence or renew it."""

from datetime import datetime, timedelta, timezone
from io import BytesIO

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import models, media_monitor, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.industry_worker import process_workspace
from generic_agents.worker import process_once
from tests.test_fire_batch_locations import _original
from tests.test_fire_continuity import alarms
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok

LEFT = [0.1, 0.3, 0.17, 0.34]
RIGHT = [0.68, 0.29, 0.73, 0.34]


def _view(i, dark):
    pic = Image.new("RGB", (240, 144), "navy" if dark else "lightblue")
    drawing = ImageDraw.Draw(pic)
    for x in range(0, 240, 12):
        drawing.rectangle([x, 74 - x % 19, x + 12, 144], fill="darkgreen")
    drawing.text((165, 7), str(i), fill="white")
    stream = BytesIO()
    pic.save(stream, "JPEG", quality=92)
    return stream.getvalue()


@pytest.fixture
def polling(station, monkeypatch):  # noqa: F811
    wid, url, current, change, _ = station
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    photos = {}

    class Clock(datetime):
        delta = 0

        @classmethod
        def now(cls, tz=None):
            return (start + timedelta(seconds=cls.delta)).astimezone(tz)

    monkeypatch.setattr(models, "datetime", Clock)
    monkeypatch.setattr(media_monitor, "clock", lambda db: models.now())

    def read(
        seconds,
        *,
        box=LEFT,
        score=0.72,
        dark=False,
        manual=False,
        duplicate=None,
        count=1,
        bad=False,
        second=None,
        broken=False,
    ):
        Clock.delta = seconds
        if manual:
            _ok(change("check"))

        def capture(*args):
            if broken:
                raise TimeoutError()
            return [
                (
                    models.now() - timedelta(milliseconds=100 * (count - 1 - i)),
                    _view(duplicate if duplicate is not None else seconds + i, dark),
                )
                for i in range(count)
            ]

        def infer(batch, *args):
            alarm = score >= 0.5
            return [
                dict(
                    smoke_probability=score,
                    secondary_score=0.85 if second else 0.1,
                    secondary_box=second,
                    alarm=alarm,
                    follow_up=alarm,
                    box=box,
                    follow_up_box=box if alarm else None,
                    category="alert" if alarm else "weak",
                    visibility="limited" if bad else "detail",
                    reason="疑似烟雾",
                )
                for _ in batch
            ]

        monkeypatch.setattr(worker, "capture", capture)
        monkeypatch.setattr(worker, "infer", infer)
        assert worker.watch_once(wid)
        state = current()
        if broken:
            assert state["issue"]
            return
        assert not state["issue"]
        key = state["latest"].get("signal")
        if key:
            with Session(engine()) as db, db.begin():
                db.execute(
                    models.Job.__table__.update()
                    .where(
                        models.Job.workspace_id == wid, models.Job.status == "queued"
                    )
                    .values(available_at=start - timedelta(seconds=120))
                )
            assert process_once(
                workspace_id=wid, kinds=["process_observation"], deliver=False
            )
            if state["latest"]["alarm"]:
                photos[key] = capture()[0][1] if count == 1 else None
        process_workspace(wid)
        engine().dispose()
        return alarms(wid)

    read.clock = Clock
    return read, photos, wid, url


@pytest.mark.parametrize("count", [1, 5])
def test_repeated_poll_keeps_all_originals_and_first_deadline(client, polling, count):
    read, photos, wid, url = polling
    first = read(0, count=count)
    ((key, task),) = first.items()
    for at in (60, 120, 180, 240, 300, 360):
        found = read(at, score=0.42 if at in (60, 120, 240, 300) else 0.72, count=count)
    assert len(found) == 3 and set(found.values()) == {task}
    assert set(found) == set(photos)
    if count == 1:
        assert all(
            _original(client, url, task, signal) == photos[signal] for signal in found
        )
    with Session(engine()) as db:
        sent = list(
            db.scalars(
                select(models.Audit).filter_by(
                    workspace_id=wid, action="industry.alert.escalated"
                )
            )
        )
        assert len(sent) == 1 and sent[0].object_id == task
    assert _ok(client.get(url + "/tasks/" + task))["alert"]["waiting"]


@pytest.mark.parametrize(
    "condition",
    [
        "gap",
        "dark",
        "manual",
        "weak",
        "moved",
        "duplicate",
        "replay",
        "hidden",
        "secondary",
        "broken",
        "signed",
        "tamper",
    ],
)
def test_never_group_if_evidence_is_uncertain(polling, condition, station):  # noqa: F811
    read, _, wid, url = polling
    ((signal, task),) = read(0).items()
    if condition == "signed":
        from tests.test_industry_tasks import _post

        task_url = url + "/tasks/" + task
        staff = station[2].staff
        _post(staff, task_url, _ok(staff.get(task_url)), "accept")
    if condition == "tamper":
        with Session(engine()) as db, db.begin():
            row = db.scalar(
                select(models.Audit).filter_by(
                    workspace_id=wid, action="industry.video.frame", object_id=signal
                )
            )
            row.data = dict(row.data, poll_area={})
    options = {
        "weak": {"score": 0.05},
        "moved": {"box": RIGHT},
        "duplicate": {"duplicate": 0},
        "hidden": {"bad": True},
        "secondary": {"second": RIGHT},
        "manual": {"manual": True},
        "broken": {"broken": True},
        "dark": {"dark": True},
    }.get(condition, {})
    if condition != "gap":
        read(60, **dict({"score": 0.42}, **options))
    read(120, score=0.4, duplicate=0 if condition == "replay" else None)
    last = read(180, dark=condition == "dark")
    assert len(set(last.values())) == 2 and task in last.values()


def history_sequence(polling):
    read, photos, _, url = polling
    ((first, task),) = read(0).items()
    for at in (60, 120, 180, 240, 300, 360):
        cases = read(at, score=0.72 if at % 180 == 0 else 0.42)
    assert len(cases) == 3 and set(cases.values()) == {task}
    return first, task, url + "/tasks/" + task, photos


@pytest.mark.parametrize("end", ["expiry", "withdrawal", "corrupt"])
def test_old_frames_only_for_authorized_comparison(polling, station, end):  # noqa: F811
    first, task, path, photos = history_sequence(polling)
    duty = station[2].staff
    items = _ok(duty.get(path))["incident_evidence"]
    (old,) = items["previous_alarms"]
    assert old["frame"] == first and old["origin"] and old["same_camera_pair"]
    assert old["review_only"] and old["same_camera_order"] == 1
    assert not any(r.get("frame") == first for r in items["items"])
    assert sorted(
        r["same_camera_order"] for r in items["items"] if r.get("triggered")
    ) == [2, 3]
    assert _original(duty, station[1], task, first) == photos[first]
    if end == "withdrawal":
        _ok(station[3]("stop"))
    elif end == "expiry":
        polling[0].clock.delta = 900
    else:
        with Session(engine()) as db, db.begin():
            frame = db.scalar(
                select(models.Audit).filter_by(
                    workspace_id=station[0],
                    action="industry.video.frame",
                    object_id=first,
                )
            )
            frame.data = dict(frame.data, poll_key="damaged")
    engine().dispose()
    assert duty.get(path + "/frames/" + first).status_code == 404
    remaining = _ok(duty.get(path))["incident_evidence"]
    assert first not in [r["frame"] for r in remaining.get("previous_alarms", [])]
    assert not _ok(duty.get(path))["incident_evidence"].get("previous_alarms")
