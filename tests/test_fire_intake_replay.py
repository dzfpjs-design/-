"""Replay opened camera samples with frozen media times, batching and receipt offsets."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, Job
from generic_agents.worker import process_once
from tests.test_fire_continuous_watch import start
from tests.test_fire_dispatch_browser import isolated
from tests.test_fire_parallel_review import fail
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok

PINS = {
    # Millisecond truncation ties 702 and 709. Retain this negative control:
    # the timing reset in the replay was not present on the original feed.
    "rtsp": ("f24864fdee7a472398cd30937f1b586a94b7fc8794160ad1cecd9a5994a48047", 25, [1, 65, 709]),
    "rtsp-wide": ("71af2861ab454c4c330224176562db820a12a88bf60b3de3509de8f473fa833a", 24, [22, 57, 813, 827]),
    "wire126": ("02b8b9dc38c97b557a1721183bd89e4e8077eb73c0b6c2cf1ffb262936a2b701", 44, [1, 65]),
    "wire127": ("f7066d8860c4a05bc05c54d1276650398ad8879e0cc7e91a6b7e30f0273d29e7", 44, [1, 65]),
}


def location(run):
    return {"wire126": "GA_FIRE_ORDER_PRECISE", "wire127": "GA_FIRE_ORDER_DECODE"}.get(
        run, "GA_FIRE_ORDER_REPLAY")


def samples(run):
    tag, count, marks = PINS[run]
    folder = location(run)
    raw = (Path(os.environ[folder]) / run / "same.json").read_bytes()
    assert sha256(raw).hexdigest() == tag
    report = json.loads(raw)
    assert not report["field_evidence"] and not report["deploy"] and not report["acceptance"]
    clip = report["data"]["pos04"]
    batches = clip["batches"][:count]
    if run in ("wire126", "wire127"):
        assert len(clip["batches"]) == count
        assert [d["clock"]["ordinal"] for d in clip["decisions"] if d["created"]] == marks
    root = Path(os.environ["GA_WIRE_ORIGINAL"]) / "pos04" / "relay"
    files = {x["jpeg"]: int(x["index"]) for x in json.loads((root / "frames.json").read_bytes())}
    images = {}
    previous = 0
    for batch in batches:
        for frame in batch["frames"]:
            i = frame["ordinal"]
            photo = (root / f"{files[frame['digest']]:06d}.jpg").read_bytes()
            assert i > previous and sha256(photo).hexdigest() == frame["digest"]
            images[i] = photo
            previous = i
    return batches, images, marks


def deliver(wid, signals, reverse):
    with Session(engine()) as db:
        pending = list(db.scalars(select(Job).filter_by(
            workspace_id=wid, kind="process_observation", status="queued").order_by(Job.available_at)))
        jobs = {j.data["observation_id"]: j.id for j in pending}
        assert set(jobs) == set(signals)
    order = [signals[key] for key in jobs]
    if reverse and len(jobs) > 1:
        # A worker finishes processing the later photo first. Only the delivery
        # order changes. Receipts, camera clocks and captured bytes are untouched.
        jobs = dict(sorted(jobs.items(), key=lambda item: signals[item[0]], reverse=True))
    for job in jobs.values():
        assert process_once(job_id=job if reverse else None, workspace_id=wid,
                            kinds=["process_observation"], deliver=False)
        process_workspace(wid)
    return order


def receipt_us(row):
    return row.get("received_us", row["received"] * 1000)


def sample_us(row):
    return row.get("decoded_us", receipt_us(row))


@pytest.mark.skipif(not os.getenv("GA_FIRE_ORDER_REPLAY"), reason="Requires local FIRESENSE clock record")
def test_colliding_receipts(client, account, monkeypatch):
    """One counterfactual only. Never repair a server timestamp or use this as a field record."""
    isolated()
    batches, images, marks = samples("rtsp")
    rows = [r for b in batches for r in b["frames"]]
    ties = [(a["ordinal"], b["ordinal"]) for a, b in zip(rows, rows[1:])
            if receipt_us(a) == receipt_us(b)]
    assert ties == [(702, 709)] and marks == [1, 65, 709]
    photo = next(r for r in rows if r["ordinal"] == 709)
    photo["received_us"] = receipt_us(photo) + 1
    _verify_intake(client, account, monkeypatch, "counterfactual", False, batches, images, [1, 65])


@pytest.mark.parametrize("run,reverse", [("rtsp", False), ("rtsp-wide", False), ("rtsp-wide", True),
                                         ("wire126", False), ("wire127", False)])
def test_fixed_intake(client, account, monkeypatch, run, reverse):
    if not os.getenv(location(run)):
        pytest.skip("Requires pinned local FIRESENSE batches")
    isolated()
    batches, images, expected = samples(run)
    _verify_intake(client, account, monkeypatch, run, reverse, batches, images, expected)


def _verify_intake(client, account, monkeypatch, run, reverse, batches, images, expected):
    t0 = sample_us(batches[0]["frames"][0])
    for live in _station(client, account):
        wid, current, _ = start(client, live)
        seen, queued, trace, sections = {}, [], [], []
        url = live[1]
        api = url + "/tasks/"

        infer = worker.infer

        def scored(batch, *args):
            rows = infer(batch, *args)
            sections.append([f[1] for f in batch.media])
            for frame, row in zip(batch.media, rows, strict=True):
                trace.append(dict(ordinal=frame[1], alarm=row["alarm"], weak=row["category"] == "weak",
                                  view=row.get("view_check"), changed=row.get("view_changed", False)))
            return rows

        def replay(gateway, channel, deadline, permit, submit, **options):
            stamp, start_at = permit.stamp(), time.monotonic()
            for entry in batches:
                batch = Capture()
                for row in entry["frames"]:
                    offset, arrival = sample_us(row) - t0, receipt_us(row) - t0
                    assert 0 <= offset <= arrival < 60000000
                    batch.append((stamp + timedelta(microseconds=offset), images[row["ordinal"]]))
                    batch.media.append((row["pts"], row["ordinal"]))
                    if run == "wire127":
                        batch.deliveries.append(stamp + timedelta(microseconds=arrival))
                time.sleep(max(0., start_at + arrival/1000000 - time.monotonic()))
                permit()
                first = len(sections)
                submit(batch)
                with Session(engine()) as db:
                    events = list(db.scalars(select(Audit).filter_by(
                        workspace_id=wid, action="industry.video.frame").where(
                        Audit.data["segment_batch"].as_integer().between(first + 1, len(sections)))))
                    signals = {e.object_id: e.data["media_clock"]["ordinal"] for e in events}
                if signals:
                    seen.update(signals)
                    queued.extend(deliver(wid, signals, reverse))

        monkeypatch.setattr(worker, "infer", scored)
        monkeypatch.setattr(worker, "read_segment", replay)
        monkeypatch.setattr(worker, "_blocked", fail)
        assert worker.watch_once(wid)
        engine().dispose()
        with Session(engine()) as db:
            opened = list(db.scalars(select(Audit).filter_by(workspace_id=wid, action="industry.alert.created")
                                     .order_by(Audit.created_at)))
            signals = [event.data["signal_id"] for event in opened]
            tasks = [event.object_id for event in opened]
            reasons = [event.data.get("association") for event in opened]
        actual = [seen[s] for s in signals]
        pairs = []
        duty = client if _ok(client.get(api+tasks[-1]))["can_handle"] else current.staff
        for task, signal, i in zip(tasks, signals, actual, strict=True):
            path = api+task
            frame = duty.get(path+"/frames/"+signal)
            assert frame.status_code == 200 and frame.content == images[i]
            adjacent = _ok(duty.get(path))["incident_evidence"].get("camera_pairs", [])
            pairs.append([tasks.index(a["peer"]) for a in adjacent])
        if folder := os.getenv("GA_FIRE_ORDER_RESULT"):
            summary = dict(run=run, reverse=reverse, batches=len(batches), frames=len(images),
                           queued=queued, intake=actual, reason=reasons, comparisons=pairs,
                           field_evidence=False, acceptance=False, trace=trace, sections=sections)
            with (Path(folder) / f"{run}-{'reverse' if reverse else 'queue'}.json").open("x") as f:
                json.dump(summary, f)
        archive = [r for b in batches for r in b["frames"]]
        expected_sections = [[r["ordinal"] for r in b["frames"]] for b in batches]
        if run == "rtsp":
            assert expected_sections[21] == [702, 709, 716, 723, 730]
            expected_sections[21:22] = [[702], [709, 716, 723, 730]]
        assert sections == expected_sections
        assert [x["ordinal"] for x in trace] == [f["ordinal"] for f in archive]
        assert [x["ordinal"] for x, f in zip(trace, archive, strict=True)
                if x["alarm"] != f["alarm"] or x["weak"] != f["weak"]] == []
        if run in ("wire126", "wire127"):
            assert len(archive) == 214
            assert [x["ordinal"] for x, f in zip(trace, archive, strict=True)
                    if x["view"] != f["view"] or x["changed"] != f["changed"]] == []
        if run == "rtsp":
            control = json.dumps(trace, sort_keys=True, separators=(",", ":")).encode()
            assert sha256(control).hexdigest() == "53e6552c9872520e765eae8e2bee5ea3cf736b4a252d78020e3ec26a02c8f6b3"
        assert sorted(seen.values()) == expected
        assert queued == expected
        assert actual == (expected[:2] + expected[2:][::-1] if reverse else expected)
        assert len(set(tasks)) == len(expected) == _ok(duty.get(url+"/alerts"))["total"]
        assert all(sorted(peers) == [j for j in range(len(expected)) if abs(i-j) == 1]
                   for i, peers in enumerate(pairs)), pairs
        comparison = _ok(duty.get(api+tasks[-1]+"/camera-pairs/"+tasks[-2]))
        assert comparison.get("capture_reversed", False) is reverse
        assert [item["frame"] for item in comparison["items"]] == signals[-2:]
        assert not comparison["decision"] and "dispatch" not in comparison
        assert not process_once(workspace_id=wid, kinds=["process_observation"], deliver=False)
        process_workspace(wid)
        assert _ok(duty.get(url+"/alerts"))["total"] == len(expected)
        if reverse and os.getenv("GA_DISPATCH_DESK") == "1":
            from tests.test_fire_dispatch_browser import exercise
            pair = (duty, None, api, *tasks[-2:], *signals[-2:])
            remainder = dict(zip(signals[:-2], tasks[:-2], strict=True))
            exercise(pair, live, monkeypatch, 390, late=True, unaffected=remainder)
