"""Operator rechecks from polling cameras must survive the next automatic read."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from generic_agents import (
    fire_stream_recheck as recheck,
    industry_video_worker as worker,
)
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import Audit, MediaChannel, Observation, now
from tests.test_fire_continuous_watch import picture
from tests.test_fire_obscured_evidence import quiet
from tests.test_fire_stream_recheck import _ready
from tests.test_industry_video import process, station as poll_station
from tests.test_setup_trial import _ok


station = poll_station


def _read(db, wid):
    return db.scalars(select(Watch).filter_by(workspace_id=wid)).one()


def _request(station):
    wid, _, current, change, _ = station
    assert not current()["continuous"]
    _ok(change("check"))
    # A new session sees the request even if the API client is closed immediately.
    with Session(engine()) as db:
        data = _read(db, wid).data
        assert data["requested"] and data["recheck"]["state"] == "pending"
        assert data["recheck"]["at"] == data["checked"]
    row = current()
    assert row["requested"] and row["recheck"]["state"] == "pending"
    assert not row["recheck"].get("signal")
    assert change("check").status_code == 409
    return row["recheck"]["at"]


def _stored_request(wid, *, age=0, legacy=False):
    # Simulate the persisted state left by a previous release, without sleeping
    # or changing the wall clock for other workspaces.
    with Session(engine()) as db, db.begin():
        row = _read(db, wid)
        state = dict(row.data)
        if age:
            state["checked"] = (now() - timedelta(seconds=age)).isoformat()
            state["recheck"] = dict(state["recheck"], at=state["checked"])
        if legacy:
            state.pop("recheck", None)
        row.data = state


def _capture(monkeypatch, color, *, instant=None):
    shot = (instant or now(), picture(color)[0][1])
    monkeypatch.setattr(worker, "capture", lambda *args: [shot])
    monkeypatch.setattr(worker, "infer", lambda *args: [quiet()])
    return shot


def _failed(current):
    state = current()
    assert not state["requested"]
    record = state["recheck"]
    assert record["state"] == "failed" and record["reason"]
    assert not record.get("signal")


@pytest.mark.parametrize("legacy", [False, True])
def test_poll_request_survives_reload_and_keeps_its_authorized_image(
    client, station, monkeypatch, legacy
):
    wid, url, current, change, _ = station
    alarm_detector = worker.infer
    _request(station)
    if legacy:
        _stored_request(wid, legacy=True)
    engine().dispose()
    assert current()["requested"]
    selected = _capture(monkeypatch, "gold")
    assert worker.watch_once(wid)
    engine().dispose()
    image = _ready(client, url, current, selected, False)
    signal = current()["recheck"]["signal"]
    with Session(engine()) as db, db.begin():
        row = _read(db, wid)
        assert row.data["recheck"]["signal"] == signal
        receipt = db.scalars(
            select(Audit).filter_by(
                workspace_id=wid, action="industry.video.rechecked", object_id=signal
            )
        ).one()
        assert receipt.data["requested"] == row.data["checked"]
        assert receipt.data["receipt"] == row.data["receipt"]
        row.due = now() - timedelta(seconds=1)
    monkeypatch.setattr(worker, "capture", lambda *args: picture("red"))
    monkeypatch.setattr(worker, "infer", alarm_detector)
    assert worker.watch_once(wid)
    engine().dispose()
    after = current()
    assert after["latest"]["alarm"] and after["frame"]["signal"] != signal
    assert _ready(client, url, current, selected, False) == image
    with Session(engine()) as db, db.begin():
        channel = db.get(MediaChannel, _read(db, wid).channel_id)
        channel.data = {**channel.data, "read_authorized": False}
    assert client.get(image).status_code in (403, 404, 409)


@pytest.mark.parametrize("legacy", [False, True])
def test_expired_poll_never_claims_a_later_automatic_photo(
    client, station, monkeypatch, legacy
):
    wid, url, current, _, _ = station
    _request(station)
    _stored_request(wid, age=61, legacy=legacy)
    _failed(current)
    _capture(monkeypatch, "green")
    assert worker.watch_once(wid)
    engine().dispose()
    _failed(current)
    with Session(engine()) as db:
        assert not _read(db, wid).data["requested"]
        assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid))
    _request(station)
    new = _capture(monkeypatch, "blue")
    assert worker.watch_once(wid)
    _ready(client, url, current, new, False)


def test_failed_poll_capture_is_retryable_and_does_not_reuse_an_old_frame(
    client, station, monkeypatch
):
    wid, url, current, change, _ = station
    _request(station)

    def interrupted(*args):
        raise TimeoutError("camera offline")

    monkeypatch.setattr(worker, "capture", interrupted)
    assert worker.watch_once(wid)
    engine().dispose()
    _failed(current)
    assert current()["issue"] and change("check").status_code == 409
    _stored_request(wid, age=11)
    _request(station)
    selected = _capture(monkeypatch, "green")
    assert worker.watch_once(wid)
    assert not current()["issue"]
    image = _ready(client, url, current, selected, False)
    _ok(change("stop"))
    assert client.get(image).status_code == 404


def test_poll_can_answer_in_the_same_clock_tick(client, station, monkeypatch):
    wid, url, current, _, _ = station
    at = datetime.fromisoformat(_request(station))
    selected = _capture(monkeypatch, "navy", instant=at)
    assert worker.watch_once(wid)
    _ready(client, url, current, selected, False)


def test_broken_poll_receipt_does_not_rollback_primary_alarm(
    client, station, monkeypatch
):
    wid, url, current, _, _ = station
    _request(station)
    attempts = []

    def broken(db, *args):
        attempts.append(True)
        db.execute(text("SELECT 1/0"))

    monkeypatch.setattr(recheck, "audit", broken)
    assert worker.watch_once(wid)
    assert attempts == [True]
    engine().dispose()
    _failed(current)
    row = current()
    assert row["latest"]["alarm"] and row["frame"]["signal"] == row["latest"]["signal"]
    assert not row["issue"]
    process(wid)
    assert _ok(client.get(url + "/alerts"))["total"] == 1


@pytest.mark.parametrize("case", ["earlier", "interrupted", "duplicate", "unusable"])
def test_poll_never_signs_an_old_or_unusable_photo(station, monkeypatch, case):
    wid, _, current, _, _ = station
    if case == "duplicate":
        assert worker.watch_once(wid)
        process(wid)
    requested = datetime.fromisoformat(_request(station))
    if case == "earlier":
        _capture(monkeypatch, "navy", instant=requested - timedelta(microseconds=1))
    elif case == "interrupted":
        # A prior reader opened this reservation and disappeared. The next
        # automatic read has different authority to answer the operator.
        assert worker._claim(wid)
        with Session(engine()) as db, db.begin():
            row = _read(db, wid)
            until = now() - timedelta(seconds=1)
            row.due = until
            row.data = {**row.data, "stream_until": until.timestamp(), "receipt": "interrupted"}
        _capture(monkeypatch, "gold")
    elif case == "unusable":
        _capture(monkeypatch, "black")
        monkeypatch.setattr(worker, "infer", lambda *args: [dict(quiet(), signal_missing=True)])
    assert worker.watch_once(wid)
    engine().dispose()
    _failed(current)
    if case == "duplicate":
        assert current()["latest"]["duplicate"]
    with Session(engine()) as db:
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=wid, action="industry.video.rechecked"))
        if case != "duplicate":
            assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid))
