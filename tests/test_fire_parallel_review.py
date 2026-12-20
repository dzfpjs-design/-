"""Committed camera hints in a disposable PostgreSQL workspace."""

from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_parallel_review import ReviewLane, Ticket, _ACTION
from generic_agents.fire_review import FireFrame
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import Audit, MediaChannel, Observation
from tests.test_fire_continuous_watch import start, picture
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint
from tests import test_industry_video
from tests.test_industry_video import process
from tests.test_setup_trial import _ok

station = test_industry_video.station
PINS = ("a"*64, "b"*64)
MODEL = "c"*64
AREA = [.1, .2, .3, .4]


class Lane(ReviewLane):
    def __init__(self, workspace, localize, pins=PINS, model=MODEL):
        super().__init__(workspace, pins, model, localize)
        self.futures = []
        self.offered = []

    def _submit(self, job):
        self.offered.append(job)
        return super()._submit(job)

    def offer(self, *args):
        future = super().offer(*args)
        if future:
            self.futures.append(future)
        return future


def one(raw=None):
    batch = Capture()
    stamp, image = picture("red")[0]
    batch.append((stamp, raw or image))
    batch.media = [(0, 1)]
    return batch


def weak(batch, *args):
    features = _frame(box=AREA, smoke_probability=.34, secondary_box=None, secondary_score=.01)
    return [dict(features, alarm=False, category="weak", visibility="detail",
                 observation_issue="single_frame", reason="单帧疑点")]


def fail(p, identity, lease, stage, exc):
    raise exc


def records():
    with Session(engine()) as db:
        receipts = list(db.scalars(select(Audit).filter_by(action=_ACTION)))
        return len(receipts), len(list(db.scalars(select(Observation))))


@pytest.mark.parametrize("untimed", [False, True])
def test_stored_hint_after_commit_is_idempotent_and_not_a_label(client, station, monkeypatch, untimed):
    wid, current, change = start(client, station)
    path = _endpoint(station[1], current)
    photo = one()[0][1]
    localize = Mock(return_value=AREA)
    lane = Lane(wid, localize)

    def read(g, c, d, permit, submit):
        batch = one(photo)
        if untimed:
            from generic_agents.fire_media_clock import UNKNOWN
            batch.media = [(UNKNOWN, 1)]
        submit(batch)
        assert len(lane.futures) == 1
        localize.assert_not_called()
        process(wid)
        assert lane.futures[0].result(timeout=5) == "saved"
        # A replacement processor has no in-memory duplicate history.
        replacement = Lane(wid, localize)
        try:
            assert replacement._submit(lane.offered[0]).result(timeout=5) == "expired"
        finally:
            replacement.close()

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", weak)
    monkeypatch.setattr(worker, "_blocked", fail)
    try:
        assert worker.watch_once(wid, review_lane=lane)
    finally:
        lane.close()
    localize.assert_called_once_with(photo)
    engine().dispose()
    assert records() == (1, 1)
    assert _ok(client.get(station[1]+"/alerts"))["total"] == 0
    pending, = _ok(client.get(path+"?view=hints"))["frames"]
    assert pending["review_cue"] == AREA and "region" not in pending and not pending["label"]
    assert "local_location" not in pending
    assert current.staff.get(path+"/hint/"+pending["id"]).status_code == 403
    _change(client, path, "hint_label", frame_id=pending["id"], label="uncertain")
    assert not _ok(client.get(path+"?view=hints"))["frames"]
    with Session(engine()) as db:
        saved = db.get(FireFrame, pending["id"])
        assert saved.label == "uncertain" and "region" not in saved.data
        if untimed:
            assert "pair_source" not in saved.data and "temporal" not in saved.data
            assert saved.data["opening_source"]["clock"] == dict(pts_us=None, ordinal=1)


def test_cancelled_queue_restores_capacity_and_coalesces_jobs():
    started, resume = Event(), Event()
    lane = Lane("workspace", Mock())
    token = Ticket("workspace", "owner", "watch", "active", "lease", "receipt", 1, "one", MODEL)

    def paused(job):
        started.set()
        if not resume.wait(5):
            raise TimeoutError
        return job.signal

    lane._process = paused
    try:
        first = lane._submit(token)
        assert started.wait(1)
        assert lane._submit(token) is first
        for i in range(3):
            queued = lane._submit(replace(token, signal=str(i)))
            assert lane._submit(replace(token, signal="full")) is None
            assert queued.cancel()
        last = lane._submit(replace(token, signal="last"))
        resume.set()
        assert first.result(timeout=1) == "one" and last.result(timeout=1) == "last"
    finally:
        resume.set()
        lane.close()


@pytest.mark.parametrize("reason", ["stop", "annotate", "reconnect", "receipt", "revoke", "deadline", "switch"])
def test_late_location_cannot_override_current_state(client, station, monkeypatch, reason):
    wid, current, change = start(client, station)
    path = _endpoint(station[1], current)
    started, resume = Event(), Event()
    outcome = []

    def localize(photo):
        started.set()
        if not resume.wait(15):
            raise TimeoutError
        return AREA

    lane = Lane(wid, localize)

    def finish():
        resume.set()
        outcome.append(lane.futures[0].result(timeout=5))

    def read(g, c, d, permit, submit):
        submit(one())
        process(wid)
        assert started.wait(6)
        if reason == "reconnect":
            raise EOFError("camera unavailable")
        if reason in ("stop", "switch"):
            _ok(change("stop"))
            if reason == "switch":
                with Session(engine()) as db, db.begin():
                    old = db.scalar(select(MediaChannel).filter_by(workspace_id=wid))
                    db.add(MediaChannel(workspace_id=wid, gateway_id=old.gateway_id, path="valley",
                                        data={**old.data, "name": "山谷"}))
                row = current()
                channel, = [v for v in row["channels"] if v["name"] == "山谷"]
                command = {k: row[k] for k in ("version", "grant_id", "grant_version")}
                command.update(action="start", channel_id=channel["id"], continuous=True,
                               monitoring_consent=channel["continuous_consent"])
                _ok(client.put(station[1]+"/video-watch", json=command))
                assert current()["channel_id"] == channel["id"]
        elif reason == "annotate":
            frame, = _ok(client.get(path+"?view=hints"))["frames"]
            _change(client, path, "hint_label", frame_id=frame["id"], label="uncertain")
        else:
            with Session(engine()) as db, db.begin():
                watch = db.scalar(select(Watch).filter_by(workspace_id=wid))
                if reason == "receipt":
                    frame = db.scalar(select(FireFrame).filter_by(workspace_id=wid))
                    frame.data = {**frame.data, "hint": "0"*64}
                elif reason == "revoke":
                    channel = db.get(MediaChannel, watch.channel_id)
                    channel.data = {**channel.data, "read_authorized": False, "generation": 2}
                else:
                    watch.data = {**watch.data, "stream_until": 1}
        finish()

    def fresh(g, c, d, permit, submit):
        permit()
        assert current()["streaming"]
        finish()
        submit(one(picture("blue")[0][1]))

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", weak)
    try:
        assert worker.watch_once(wid, review_lane=lane)
        if reason == "reconnect":
            assert current()["issue"] and not current()["streaming"]
            _ok(change("check"))
            monkeypatch.setattr(worker, "read_segment", fresh)
            monkeypatch.setattr(worker, "_blocked", fail)
            assert worker.watch_once(wid, review_lane=lane)
            assert not current()["issue"]
    finally:
        resume.set()
        lane.close()
    assert outcome == ["expired"]
    assert records()[0] == 0
    with Session(engine()) as db:
        frames = list(db.scalars(select(FireFrame).filter_by(workspace_id=wid)))
        assert frames and not any("local_location" in frame.data for frame in frames)
        if reason == "annotate":
            assert frames[0].label == "uncertain"
    if reason == "switch":
        assert not _ok(client.get(path+"?view=hints"))["frames"]
        assert client.get(path+"/hint/"+frames[0].id).status_code != 200


def test_model_failure_retry_and_readback_integrity(client, station, monkeypatch):
    wid, current, _ = start(client, station)
    path = _endpoint(station[1], current)
    localize = Mock(side_effect=[TimeoutError(), [.6, .6, .8, .8], [0, 0, 1, 1], AREA])
    lane = Lane(wid, localize)

    def read(g, c, d, permit, submit):
        submit(one())
        process(wid)
        job, = lane.offered
        assert lane.futures[0].result(timeout=6) == "unavailable"
        for fields in (dict(workspace="foreign"), dict(actor="other"), dict(revision="e"*64),
                       dict(receipt="old"), dict(batch=job.batch+1), dict(activation="old")):
            assert lane._submit(replace(job, **fields)).result(timeout=5) == "expired"
        for expected in ("no_match", "invalid", "saved"):
            assert records() == (0, 1)
            assert lane._submit(job).result(timeout=5) == expected

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", weak)
    monkeypatch.setattr(worker, "_blocked", fail)
    try:
        assert worker.watch_once(wid, review_lane=lane)
    finally:
        lane.close()
    assert records() == (1, 1)
    assert localize.call_count == 4
    frame, = _ok(client.get(path+"?view=hints"))["frames"]
    assert frame["review_cue"] == AREA
    with Session(engine()) as db, db.begin():
        audit = db.scalar(select(Audit).filter_by(action=_ACTION))
        audit.data = {**audit.data, "binding": "f"*64}
    frame, = _ok(client.get(path+"?view=hints"))["frames"]
    assert not frame.get("review_cue") and not frame.get("label")


def test_live_alert_delivered_while_review_inference_is_still_blocked(client, station, monkeypatch):
    wid, current, _ = start(client, station)
    started, resume = Event(), Event()

    def held(photo):
        started.set()
        if not resume.wait(15):
            raise TimeoutError
        return AREA

    lane = Lane(wid, held)
    alarm = dict(smoke_probability=.83, secondary_score=.84, box=AREA, secondary_box=AREA,
                 alarm=True, follow_up=True, category="broad", reason="烟雾核查")

    def read(g, c, d, permit, submit):
        submit(one())
        process(wid)
        assert started.wait(6)
        permit()
        batch = one(picture("blue")[0][1])
        batch.media = [(250000, 2)]
        submit(batch)
        process(wid)
        assert current()["latest"]["alarm"]
        assert records() == (0, 2)
        assert _ok(client.get(station[1]+"/alerts"))["total"] == 1
        future, = lane.futures
        assert not future.done()
        resume.set()
        assert future.result(timeout=5) == "saved"

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", Mock(side_effect=[weak(None), [alarm]]))
    monkeypatch.setattr(worker, "_blocked", fail)
    try:
        assert worker.watch_once(wid, review_lane=lane)
    finally:
        resume.set()
        lane.close()
    engine().dispose()
    assert current()["latest"]["alarm"]
    assert records() == (1, 2)
    assert _ok(client.get(station[1]+"/alerts"))["total"] == 1
