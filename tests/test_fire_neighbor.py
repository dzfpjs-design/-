"""One accountable correction, no acknowledgement, dispatch or extra observations."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker, fire_neighbor
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_neighbor_review import REVIEW
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.models import Audit, Observation, now
from tests.test_fire_continuous_watch import picture, start
from tests.test_industry_video import _station, process
from tests.test_setup_trial import _ok

A = [0.1, 0.3, 0.23, 0.6]
B = [0.72, 0.35, 0.85, 0.62]


def _images():
    return [picture(c)[0][1] for c in ["blue", "green", "orange", "brown", "cyan", "purple"]]


def _simulate(client, station, monkeypatch, *, fail=False, blind=False):
    wid, current, _ = start(client, station)
    images = _images()
    results = []

    def infer(batch, *args):
        for _, raw in batch:
            other = B if raw != images[0] else A
            results.append(
                dict(
                    smoke_probability=0.86,
                    alarm=True,
                    category="alert",
                    follow_up=True,
                    box=A,
                    follow_up_box=A,
                    secondary_score=0.78,
                    secondary_box=other,
                    visibility="detail",
                    view_stable=True,
                    reason="疑似烟雾",
                )
            )
        return results[-len(batch) :]

    def read(gateway, channel, deadline, validate, submit):
        initial = now()
        for i, raw in enumerate(images):
            time.sleep(0.04)
            validate()
            batch = Capture()
            stamp = now()
            batch.append((stamp, raw))
            batch.media.append((round((stamp - initial).total_seconds() * 1e6), i + 1))
            submit(batch)
            if i == 0:
                assert current()["latest"]["signal"]
                process(wid)
                engine().dispose()

    monkeypatch.setattr(worker, "infer", infer)
    monkeypatch.setattr(worker, "read_segment", read)
    if blind:
        monkeypatch.setattr("generic_agents.fire_sampling.hide_suggestions", lambda *_: True)
    if fail:

        def unavailable(*args):
            raise OSError("temporary failure")

        monkeypatch.setattr(fire_neighbor, "save_evidence", unavailable)
    assert worker.watch_once(wid)
    assert len(results) == len(images) and not current().get("issue")
    engine().dispose()
    with Session(engine()) as db:
        (alarm,) = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
        (obs,) = db.scalars(select(Observation).filter_by(workspace_id=wid))
        assert obs.id == alarm.signal_id
        task = station[1] + "/tasks/" + alarm.task_id
    return task, images[2]


def _views(client, task):
    return _ok(client.get(task))["incident_evidence"].get("neighbor_views", [])


def test_review(client, account, monkeypatch):
    for station in _station(client, account):
        wid, _, current, change, _ = station
        task, raw = _simulate(client, station, monkeypatch)
        staff = current.staff
        before = _ok(staff.get(task))
        (item,) = _views(staff, task)
        assert item["version"] == 0 and item["label"] is None and item["box"] == B
        assert item["kind"] == "secondary" and item["can_review"]
        assert not _views(client, task)[0]["can_review"]
        endpoint = task + "/neighbor-views/" + item["id"]
        photo = staff.get(endpoint + "/image")
        assert photo.content == raw and "no-store" in photo.headers["cache-control"]
        body = dict(request_id=str(uuid4()), version=0, label="smoke")
        assert client.post(endpoint, json=body).status_code == 403
        assert staff.get(task + "/neighbor-views/" + str(uuid4()) + "/image").status_code == 404
        first = _ok(staff.post(endpoint, json=body))
        engine().dispose()
        assert first["version"] == 1 and first["label"] == "smoke"
        assert _ok(staff.post(endpoint, json=body)) == first
        assert staff.post(endpoint, json=dict(body, label="clear")).status_code == 409
        assert staff.post(endpoint, json=dict(body, request_id=str(uuid4()))).status_code == 409
        update = dict(request_id=str(uuid4()), version=1, label="clear")
        second = _ok(staff.post(endpoint, json=update))
        engine().dispose()
        assert second["version"] == 2 and second["label"] == "clear"
        assert _views(staff, task) == [second] and _ok(staff.post(endpoint, json=body)) == second
        after = _ok(staff.get(task))
        for key in ("version", "status", "accepted_at", "current_step_id", "history"):
            assert before[key] == after[key]
        assert before["incident_evidence"]["token"] != after["incident_evidence"]["token"]
        with Session(engine()) as db:
            assert len(list(db.scalars(select(Audit).filter_by(workspace_id=wid, action=REVIEW)))) == 2
        _ok(change("stop"))
        assert not _views(staff, task)
        assert staff.get(endpoint + "/image").status_code == 404
        assert staff.post(endpoint, json=update).status_code == 404


@pytest.mark.parametrize("failure", ["blind", "storage"])
def test_no_optional_save(client, account, monkeypatch, failure):
    for station in _station(client, account):
        task, _ = _simulate(client, station, monkeypatch, fail=failure == "storage", blind=failure == "blind")
        assert not _views(client, task)
        with Session(engine()) as db:
            for action, count in [
                (fire_neighbor.SAVED, False),
                ("industry.fire.neighbor.unavailable", failure == "storage"),
            ]:
                assert (
                    bool(db.scalar(select(Audit.id).filter_by(workspace_id=station[0], action=action)))
                    == count
                )


def _replay(client, station, monkeypatch, folder):
    """Public camera stills. Replay cadence is controlled, not a measured time-to-detection."""
    import sys
    from generic_agents.industry_video_segment import batches

    source = Path(os.environ["GA_FIRE_NEIGHBOR_PHOTOS"])
    originals = [hashlib.sha256((source / f"{i:05d}.jpg").read_bytes()).hexdigest() for i in range(15)]
    assert (
        hashlib.sha256("".join(originals).encode()).hexdigest()
        == "4a4e862384f46d274348028b09832e7e3ef1e86cbf779d7bcb5c79839eaae24e"
    )
    root = folder / "wire"
    root.mkdir(mode=0o700)
    subprocess.run(
        [
            os.environ["GA_VIDEO_DECODER_PYTHON"],
            "-c",
            """
import av,sys
from pathlib import Path
from PIL import Image
from generic_agents.instance_live_video_runner import picture
source,out = map(Path,sys.argv[1:])
for i in range(15):
    with Image.open(source/f'{i:05d}.jpg') as image:
        raw=picture(av.VideoFrame.from_image(image.convert('RGB')))
        (out/f'{i}.jpg').write_bytes(raw)
""",
            str(source),
            str(root),
        ],
        timeout=30,
        check=True,
    )
    photos = [(root / f"{i}.jpg").read_bytes() for i in range(15)]
    keys = [hashlib.sha256(b).hexdigest() for b in photos]
    assert (
        hashlib.sha256("".join(keys).encode()).hexdigest()
        == "639f1743bebda8b223a76d3777620ae511b0611fbd7f33a5d6a7787bfbdf1612"
    )
    wid, current, _ = start(client, station)
    # Exercise the real packet reader, batch deadline, inference, consent and worker.
    # A slower first interval lets the original be sent before the left focus appears.
    producer = """
import sys,struct,time,pathlib
base=time.monotonic()
for i in range(15):
    raw=(pathlib.Path(sys.argv[1])/f'{i}.jpg').read_bytes()
    pts = 0 if i==0 else 1730000+(i-1)*400000
    time.sleep(max(0,base+pts/1e6-time.monotonic()))
    sys.stdout.buffer.write(struct.pack('>qII',pts,i+1,len(raw))+raw)
    sys.stdout.buffer.flush()
time.sleep(12)
"""
    counts = []

    def replay(gateway, channel, deadline, validate, submit):
        def record(batch):
            submit(batch)
            counts.append(len(batch))

        validate()
        with subprocess.Popen([sys.executable, "-c", producer, str(root)], stdout=subprocess.PIPE) as proc:
            batches(proc, min(time.monotonic() + 8, deadline), record, clocked=True, timestamp=validate.stamp)

    monkeypatch.setattr(worker, "read_segment", replay)
    assert worker.watch_once(wid)
    assert not current().get("issue") and counts[0] == 1 and sum(counts) == len(keys), counts
    process(wid)
    engine().dispose()
    with Session(engine()) as db:
        (alarm,) = db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))
        (obs,) = db.scalars(select(Observation).filter_by(workspace_id=wid))
        assert obs.id == alarm.signal_id
        (event,) = db.scalars(select(Audit).filter_by(workspace_id=wid, action=fire_neighbor.SAVED))
        assert event.object_id == obs.id
        saved = event.data["value"]
        assert saved["hit"]["kind"] == "secondary" and saved["hit"]["box"][2] < 0.5
        assert saved["frame"]["primary"][0] > 0.5
        assert saved["frame"]["sha"] == keys[3] and saved["hit"]["prior"]["sha"] == keys[2]
        task = station[1] + "/tasks/" + alarm.task_id
    original = client.get(task + "/frames/" + saved["frame"]["anchor"])
    assert original.content == photos[0]
    return task, photos[3]


@pytest.mark.skipif(not os.environ.get("GA_PLAYWRIGHT_PYTHON"), reason="Browser runner unavailable")
@pytest.mark.parametrize(
    "source",
    [
        "synthetic",
        pytest.param(
            "camera",
            marks=pytest.mark.skipif(
                not os.environ.get("GA_FIRE_NEIGHBOR_PHOTOS"), reason="Requires pinned public camera stills"
            ),
        ),
    ],
)
def test_operator_browser(client, account, monkeypatch, tmp_path, source):
    from tests.test_fire_hint_browser import _workbench
    from generic_agents.models import User
    from generic_agents.security import password_hash

    for station in _station(client, account):
        task, raw = (
            _replay(client, station, monkeypatch, tmp_path)
            if source == "camera"
            else _simulate(client, station, monkeypatch)
        )
        staff = station[2].staff
        before = _ok(staff.get(task))
        identity = _ok(staff.get("/api/me"))["user_id"]
        secret = str(uuid4())
        with Session(engine()) as db, db.begin():
            user = db.get(User, identity)
            user.password_hash = password_hash(secret)
            username = user.username
        engine().dispose()
        with _workbench(station, monkeypatch) as desk:
            payload = [desk, username, secret, hashlib.sha256(raw).hexdigest(), str(tmp_path)]
            subprocess.run(
                [
                    os.environ["GA_PLAYWRIGHT_PYTHON"],
                    str(Path(__file__).with_name("fire_neighbor_screen.py")),
                ],
                input=json.dumps(payload),
                text=True,
                check=True,
                timeout=105,
            )
        engine().dispose()
        (item,) = _views(client, task)
        assert item["label"] == "clear" and item["version"] == 2
        after = _ok(client.get(task))
        assert not after["accepted_at"] and before["version"] == after["version"]


def test_stale_decision_cannot_skip_correction(client, account, monkeypatch):
    from generic_agents.industry_worker import process_app
    from tests.test_industry_tasks import _post, _command

    for station in _station(client, account):
        task, _ = _simulate(client, station, monkeypatch)
        wid, url, current, _, _ = station
        for _ in range(10):
            row = _ok(client.get(task))
            actor = client if row["can_handle"] else current.staff
            if not _ok(actor.get(task))["can_handle"]:
                assert process_app(wid, url.split("/")[-1])
                continue
            row = _post(actor, task, row, "accept")
            row = _ok(actor.get(task))
            stage = row["coordination"]["stage"]
            if stage == "decide":
                break
            fields = {"findings": {"field": "alarm"}} if stage == "field" else {}
            _post(actor, task, row, "advance", note="已核查现场烟雾", **fields)
        else:
            pytest.fail("Did not reach decision")
        evidence = row["incident_evidence"]
        (item,) = evidence["neighbor_views"]
        end = task + "/neighbor-views/" + item["id"]
        _ok(actor.post(end, json=dict(request_id=str(uuid4()), label="uncertain", version=item["version"])))
        engine().dispose()
        current = _ok(actor.get(task))
        assert current["status"] == "in_progress" and current["version"] == row["version"]
        assert current["incident_evidence"]["token"] != evidence["token"]
        stale = _command(row, "advance", note="确认处置", evidence_token=evidence["token"])
        reply = actor.post(task, json=stale)
        assert reply.status_code == 409 and "已变化" in reply.text, reply.text[:160]


def test_repeated_support_never_blocks_primary(client, account, monkeypatch):
    from generic_agents.industry_video import IndustryVideoWatch

    for station in _station(client, account):
        wid, _, current, _, _ = station
        originals = _images()
        remaining = []
        save = fire_neighbor.save_evidence
        retries = []

        def recover(*args):
            retries.append(args[2])
            if len(retries) == 1:
                raise TimeoutError()
            return save(*args)

        monkeypatch.setattr(fire_neighbor, "save_evidence", recover)
        task, _ = _simulate(client, station, monkeypatch)
        assert retries == [originals[2]] * 2
        assert len(_views(client, task)) == 1

        def capture(gateway, channel, deadline, validate, submit):
            t0 = now()
            for i, (raw, box, other) in enumerate(remaining):
                time.sleep(0.03)
                stamp = now()
                batch = Capture()
                batch.append((stamp, raw))
                batch.media.append((int((stamp - t0).total_seconds() * 1e6), i + 1))
                submit(batch)

        def infer(batch, *_):
            _, box, other = remaining[batch.media[0][1] - 1]
            return [
                dict(
                    smoke_probability=0.92,
                    alarm=True,
                    category="alert",
                    follow_up=True,
                    box=box,
                    follow_up_box=box,
                    secondary_score=0.88,
                    secondary_box=other,
                    visibility="detail",
                    view_stable=True,
                    reason="疑似烟雾",
                )
            ]

        monkeypatch.setattr(worker, "read_segment", capture)
        monkeypatch.setattr(worker, "infer", infer)
        c = [0.38, 0.34, 0.46, 0.55]
        for sequence in [
            [(picture("black")[0][1], c, c), (originals[1], c, B), (originals[2], c, B)],
            [(originals[2], B, B)],
        ]:
            with Session(engine()) as db, db.begin():
                db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid)).due = now()
            remaining[:] = sequence
            assert worker.watch_once(wid) and not current()["issue"]
            process(wid)
        with Session(engine()) as db:
            history = list(
                db.scalars(select(Audit).filter_by(workspace_id=wid, action="industry.camera.report"))
            )
            assert len(history) == 3 and hashlib.sha256(originals[2]).hexdigest() in {
                a.data["sha"] for a in history
            }
            assert (
                len(list(db.scalars(select(Audit).filter_by(workspace_id=wid, action=fire_neighbor.SAVED))))
                == 1
            )


def test_same_batch_cannot_replay_prepublished_frames(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    monkeypatch.setattr(fire_neighbor, "marker", lambda *_: "active")
    monkeypatch.setattr(fire_neighbor, "_origin", lambda *_: ([A], "source"))
    monkeypatch.setattr(fire_neighbor, "_eligible", lambda *_: True)

    def denied(*args):
        pytest.fail("Replayed photos reached storage")

    monkeypatch.setattr(fire_neighbor, "_save", denied)
    start_time = now()
    images = _images()
    watch = SimpleNamespace(data={"receipt": "read"})
    grant = SimpleNamespace(data={"threshold": 0.5})
    batch, results = [], []
    for i, k in enumerate([1, 2, 0, 1, 2]):
        batch.append((start_time + timedelta(seconds=i * 0.3), images[k]))
        results.append(
            dict(
                smoke_probability=0.93 if k == 0 else 0.75,
                alarm=True,
                category="alert",
                box=A,
                follow_up_box=A,
                secondary_score=0.8,
                secondary_box=B if k else A,
                view_stable=True,
                visibility="detail",
                media_clock=dict(pts_us=i * 300000, ordinal=i + 1),
            )
        )
    sent = dict(signal="original", alarm=True)
    state = fire_neighbor.advance(
        None, None, watch, grant, None, batch, results, 1, {2: "original"}, sent, set()
    )
    assert state["count"] == 0 and not state["cursor"]
