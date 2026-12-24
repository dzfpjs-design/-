"""Decoder limits, one-way requests, same-exposure fencing and failure isolation."""
from datetime import datetime, timezone
import os
import socket
from struct import pack
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from generic_agents import fire_video_quality as quality
from generic_agents import fire_frame_detail as detail
from generic_agents import instance_live_video_runner as decoder
from generic_agents.fire_adjacent import CameraPipe
from generic_agents.fire_media_clock import Capture
from tests import test_industry_video

station = test_industry_video.station

BOX = [.12, .3, .2, .4]


def weak():
    return dict(smoke_probability=.43, box=BOX, secondary_score=.1, alarm=False)


def picture():
    return SimpleNamespace(width=120, height=160, rotation=90,
                           to_image=lambda: Image.new("RGB", (120, 160), color="orange"))


def test_future_frames_only_lease_end_cooldown_and_gap(monkeypatch):
    tick = [10.]
    monkeypatch.setattr(quality, "time", SimpleNamespace(monotonic=lambda: tick[0]))
    read, write = os.pipe()
    with os.fdopen(read, "rb") as source, os.fdopen(write, "wb") as target:
        control = quality.Controller("adaptive", 23.)
        control.attach(target)
        window = quality.Window(source.fileno(), 23.)
        for excluded in (dict(alarm=True), dict(view_changed=True), dict(observation_issue="stale"),
                         dict(comparison_failed=True), dict(secondary_score=None)):
            control.committed([{**weak(), **excluded}], 9.5)
        control.committed([weak()], 7.)
        assert not control.counts["requests"] and not window.active(9.95)
        control.committed([weak()], 9.9)
        assert not window.active(10.)
        assert window.active(10.3) and window.active(11.) and window.active(12.99)
        assert not window.active(13.)
        tick[0] = 21.9
        control.committed([weak()], 21.8)
        assert control.counts["requests"] == 1
        assert not window.active(21.95)
        tick[0] = 22.
        control.committed([weak()], 21.9)
        assert window.active(22.1) and not window.active(22.2, continuous=False)
        assert not window.active(22.4) and not window.active(23.)


def test_full_control_pipe_never_waits():
    read, write = os.pipe()
    with os.fdopen(read, "rb"), os.fdopen(write, "wb") as stream:
        ctl = quality.Controller("adaptive", time.monotonic()+10)
        ctl.attach(stream)
        with pytest.raises(BlockingIOError):
            for _ in range(1024*1024):
                os.write(write, b"x"*16)
        ctl.committed([weak()], time.monotonic())
        assert ctl.counts["dropped"] == 1 and ctl.counts["requests"] == 0


def test_high_failure_preserves_standard_and_requires_explicit_pipe_format(monkeypatch):
    frame = picture()
    old = decoder.picture(frame)
    draw = decoder.picture
    def encode(frame, *, quality=72):
        if quality == 90:
            raise ValueError("frame size")
        return draw(frame)
    monkeypatch.setattr(decoder, "picture", encode)
    data, flag = decoder.encoded(frame, True)
    assert flag == quality.FALLBACK and data == old
    ctl = quality.Controller("high", 100.)
    message = pack(">qII", 0, 1, len(data) | flag)+data
    for controller in (None, ctl):
        reader = CameraPipe(quality=controller)
        a, b = socket.socketpair()
        with a, b:
            a.sendall(message)
            a.shutdown(socket.SHUT_WR)
            assert reader.read(b) is None
            if not controller:
                with pytest.raises(ValueError):
                    reader.read(b)
            else:
                assert reader.read(b) is None
                assert reader.read(b)[1] == old
                assert ctl.counts["fallback"] == ctl.counts["standard"] == 1
                assert ctl.counts["bytes"] == len(old)


def test_same_source_only_bounded_and_expires():
    start = time.monotonic()
    holder = detail.Originals(start+10)
    frame = picture()
    raw = decoder.picture(frame, retain=lambda raw, im: holder.put(start, detail.key(5, 1, raw), im))
    token = detail.key(5, 1, raw)
    assert holder.get(token) == decoder.picture(frame, quality=90)
    for key in (detail.key(6, 1, raw), detail.key(5, 2, raw), detail.key(5, 1, b"other")):
        assert not holder.get(key)
    for n in range(8):
        holder.put(start, detail.key(7, n, raw), frame.to_image())
    assert not holder.get(token)
    holder.put(start-3, token, frame.to_image())
    assert not holder.get(token)
    holder.reset()
    assert not holder.frames


@pytest.mark.parametrize("failure", ["revoked", "cancelled", "mismatch", "success"])
def test_inflight_close_or_bad_reply_never_writes_result(failure):
    start = time.monotonic()
    counts = {}
    lane = detail.Inspector(start+10, counts)
    raw = decoder.picture(picture())
    frame = Capture()
    frame.append((datetime.now(timezone.utc), raw))
    frame.media = [(5, 1)]
    started, finish = Event(), Event()
    def evaluate(stamp, photo):
        assert photo == decoder.picture(picture(), quality=90)
        started.set()
        assert finish.wait(4)
        return dict(primary=.52, box=BOX)
    def serve():
        with lane.child as s:
            identity = detail._read(s, detail._KEY.size)
            data = decoder.picture(picture(), quality=90)
            if failure == "mismatch":
                identity = detail.key(7, 1, raw)
            s.sendall(identity+pack(">I", len(data))+data)
    peer = Thread(target=serve)
    peer.start()
    verify = Mock(side_effect=[None, None, ValueError("revoked") if failure == "revoked" else None])
    try:
        job = lane.offer(frame, [weak()], verify, evaluate)
        if failure != "mismatch":
            assert started.wait(2)
            assert lane.offer(frame, [weak()], verify, evaluate) is None
            assert counts["busy"] == 1
        if failure == "cancelled":
            lane.close()
            assert counts["expired"] == 1
        finish.set()
        job.result(timeout=2)
        assert counts["supported"] == counts["examined"] == int(failure == "success")
        assert counts["unavailable"] == int(failure in ("mismatch", "revoked"))
    finally:
        finish.set()
        lane.close()
        peer.join(3)
        assert not peer.is_alive()


def test_unknown_first_pts_keeps_alarm_without_credit_for_the_opening(client, station, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents import industry_video_worker as worker
    from generic_agents.industry_video import IndustryVideoWatch as Watch
    from generic_agents.fire_media_clock import UNKNOWN
    from generic_agents.fire_watch_coverage import _ms
    from tests.test_fire_continuous_watch import picture as sample, start
    from tests.test_fire_parallel_review import fail, weak as signal
    from tests.test_industry_video import process
    from tests.test_setup_trial import _ok
    wid, current, _ = start(client, station)
    packets, stamps = [], []

    def read(gateway, channel, deadline, permit, submit, *, quality):
        batch = Capture()
        for i, color in enumerate(("red", "green", "blue")):
            if i:
                time.sleep(.15)
            stamp = permit.stamp()
            stamps.append(_ms(stamp))
            batch.append((stamp, sample(color)[0][1]))
        batch.media = [(UNKNOWN, 1), ((stamps[1]-stamps[0])*1000, 2),
                       ((stamps[2]-stamps[0])*1000, 3)]
        submit(batch)

    def result(batch, *args):
        packets.append(list(batch.media))
        if batch.media[0][0] == UNKNOWN:
            return [dict(smoke_probability=.83, secondary_score=.84, box=BOX, secondary_box=BOX,
                         alarm=True, follow_up=True, category="broad", reason="烟雾核查", visibility="detail")]
        # The second interval has both a clock and a confirmed stable viewpoint.
        return [dict(signal(None)[0], view_stable=True) for _ in batch]

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", result)
    monkeypatch.setattr(worker, "_blocked", fail)
    assert worker.watch_once(wid, picture_mode="adaptive")
    process(wid)
    engine().dispose()
    assert _ok(client.get(station[1]+"/alerts"))["total"] == 1
    assert [len(p) for p in packets] == [1, 2] and not current()["issue"]
    with Session(engine()) as db:
        row = db.scalar(select(Watch).filter_by(workspace_id=wid))
        capture = row.data["capture"]
        assert capture["missing"] == 1 and capture["first_pts_us"] is None
        assert capture["unverified_ms"] == {"untimed": stamps[1]-stamps[0]}
        ledger = list(row.data["coverage"]["totals"].values())
        assert sum(d[3] for d in ledger) == stamps[1]-stamps[0]
        assert sum(d[0] for d in ledger) == stamps[2]-stamps[1]
