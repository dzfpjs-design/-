"""Three actual H.264 streams in a disposable local workspace, never a field channel."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker, industry_video_inference as inference
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_media_clock import UNKNOWN
from generic_agents.fire_watch_coverage import _ms
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, Observation, now
from generic_agents.worker import process_once
from scripts.fire_wire_probe import checked, source
from tests.test_fire_gateway_burst import devices
from tests.test_fire_parallel_review import fail
from tests.test_fire_rtsp_duty import connect, gateway
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok

CLIPS = ("pos07", "pos04", "neg04")


def references(names):
    expected, pairs = {}, {}
    for name in names:
        for parent, variant, quality in (("GA_WIRE_ORIGINAL", "relay", 72),
                                         ("GA_WIRE_DETAIL", "relay90", 90)):
            directory = Path(os.environ[parent])/name/variant
            rows = json.loads(checked(directory/"frames.json", (directory/"frames.sha").read_text()))
            for row in rows:
                key = name, row["jpeg"]
                assert expected.setdefault(key, quality) == quality
                if quality == 90:
                    pairs.setdefault((name, row['paired']), set()).add(row['jpeg'])
    return expected, pairs


def verify(wid, sources, channels, clips, traces):
    report = {}
    with Session(engine()) as db:
        watches = list(db.scalars(select(Watch).filter_by(workspace_id=wid)))
        assert len(watches) == len(CLIPS)
        for watch in watches:
            channel = watch.channel_id
            subject = next(k for k, v in channels.items() if v == channel)
            sid = sources[subject]["source_id"]
            capture = watch.data["capture"]
            audit, = db.scalars(select(Audit).filter_by(workspace_id=wid, action="industry.video.captured",
                                                         object_id=watch.id))
            assert audit.data == capture and watch.data["lease"] is None and not watch.data.get("issue")
            permissions = capture["receipt"]
            entries = traces[channel]
            frames = [f for batch in entries for f in batch["frames"]]
            assert capture["samples"] == len(frames) > 50
            # A camera joining between packets can lack the opening PTS.
            # Account for it separately and prove no valid exposure was invented.
            missing = [f["ordinal"] for f in frames if f["pts"] == UNKNOWN]
            assert not capture["resets"] and not capture["gaps"]
            assert capture["missing"] == len(missing) and missing in ([], [1])
            opening = 0
            if missing:
                assert frames[0]["ordinal"] == 1 and capture["first_pts_us"] is None
                assert len(entries[0]["frames"]) == 1
                opening = frames[1]["received"] - frames[0]["received"]
                totals = watch.data["coverage"]["totals"]
                assert 0 < opening <= 2000 and sum(day[3] for day in totals.values()) >= opening
            valid = frames[len(missing):]
            assert all(0 < b["pts"]-a["pts"] <= 2_000_000 and b["ordinal"] > a["ordinal"]
                       for a, b in zip(valid, valid[1:]))
            hashes = {f["digest"] for f in frames}
            images = list(db.scalars(select(FireFrame).join(Observation, FireFrame.signal == Observation.id)
                                     .where(Observation.source_id == sid, FireFrame.workspace_id == wid)))
            assert all(photo.data["sha"] in hashes for photo in images)
            signals = []
            alerts = list(db.scalars(select(IndustryAlarm).join(Observation, Observation.id == IndustryAlarm.signal_id)
                                     .where(Observation.source_id == sid, IndustryAlarm.workspace_id == wid)))
            for alert in alerts:
                signal = db.get(Observation, alert.signal_id)
                proof = db.scalar(select(Audit).filter_by(workspace_id=wid,
                                  object_id=signal.id, action="industry.video.frame"))
                assert proof and proof.data["receipt"] == permissions and signal.status == "processed"
                signals.append(round((alert.created_at-signal.observed_at).total_seconds(), 3))
            report[clips[channel]] = dict(batches=entries, alarms=signals, photos=len(images),
                                        quality=capture.get("jpeg"), gaps=capture["gaps"],
                                        missing_pts=missing, unverified_opening_ms=opening)
    return report


@pytest.mark.skipif(not os.getenv("GA_QUALITY_TRIAL"), reason="requires isolated local gateway and frozen frames")
@pytest.mark.parametrize("mode", ["adaptive", "high", "standard", "same"])
def test_continuous_quality_roundtrip(client, account, monkeypatch, tmp_path, mode):
    selection = ('pos03', 'pos04', 'neg04') if mode == 'same' else CLIPS
    expected, pairs = references(selection)
    inputs = (Path(os.environ["GA_FIRE_TEMPORAL"])/"FIRESENSE").resolve()
    movies = [source(inputs, name)[1] for name in selection]
    traces, captured, reviews = {}, {}, []
    original = inference.inspect_detail

    def evaluate(stamp, raw, context, *args):
        channel = context['source_id']
        primary = captured[(channel, stamp)]
        detail = sha256(raw).hexdigest()
        value = original(stamp, raw, context, *args)
        reviews.append(dict(clip=clips[channel], standard=primary, high=detail, primary=value['primary']))
        return value
    infer = worker.infer

    def observe(batch, context, *args):
        cid = context["source_id"]
        first = now()
        values = infer(batch, context, *args)
        finished = now()
        frames = []
        for (stamp, raw), clock, result in zip(batch, batch.media, values, strict=True):
            key = sha256(raw).hexdigest()
            captured[cid, stamp] = key
            frames.append(dict(pts=clock[0], ordinal=clock[1], digest=key, size=len(raw),
                               received=_ms(stamp),
                               quality=expected[clips[cid], key], alarm=result["alarm"],
                               weak=result["category"] == "weak",
                               ready_ms=round((finished-stamp).total_seconds()*1000, 2)))
        traces[cid].append(dict(frames=frames, compute_ms=round((finished-first).total_seconds()*1000, 2),
                                wait_ms=round((first-batch[-1][0]).total_seconds()*1000, 2)))
        return values

    monkeypatch.setattr(worker, "infer", observe)
    monkeypatch.setattr(inference, "inspect_detail", evaluate)
    monkeypatch.setattr(worker, "_blocked", fail)
    for station in _station(client, account):
        wid, url, _, change, _ = station
        _ok(change("stop"))
        sources = dict(islice(devices(client, url), len(CLIPS)))
        with ExitStack() as stack:
            api, rtsp, names, senders = gateway(stack, movies, tmp_path, encoded=True)
            monkeypatch.setenv("GA_MEDIA_ALLOWED_ORIGINS", api+","+rtsp)
            monkeypatch.setattr(settings(), "media_allowed_origins", api+","+rtsp)
            channels = connect(client, url, sources, names, api, rtsp)
            clips = dict(zip(channels.values(), selection, strict=True))
            traces.update({k: [] for k in clips})
            pool = stack.enter_context(ThreadPoolExecutor(len(CLIPS)))
            futures = [pool.submit(worker.watch_once, wid, picture_mode=None if mode == "standard" else mode)
                       for _ in CLIPS]
            deadline = time.monotonic()+90
            while not all(f.done() for f in futures):
                for f in futures:
                    if f.done():
                        assert f.result()
                assert all(p.poll() is None for p in senders) and time.monotonic() < deadline
                if process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
                    process_workspace(wid)
                time.sleep(.08)
            assert all(f.result() for f in futures)
        while process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
            process_workspace(wid)
        engine().dispose()
        report = verify(wid, sources, channels, clips, traces)
        total = _ok(client.get(url+"/alerts"))["total"]
        out = Path(os.environ["GA_QUALITY_TRIAL"])/(mode+".json")
        out.write_text(json.dumps(dict(mode=mode, data=report, reviews=reviews, alerts=total, field_evidence=False,
                                       acceptance=False, deploy=False), allow_nan=False))
        assert total > 0 and report["pos04"]["alarms"] and not report["neg04"]["alarms"]
        if mode == "same":
            assert reviews and any(item['clip'] == 'pos03' for item in reviews)
            assert all(item['high'] in pairs[item['clip'], item['standard']] for item in reviews)
        for name, row in report.items():
            seq = [f for batch in row["batches"] for f in batch["frames"]]
            high = sum(f["quality"] == 90 for f in seq)
            status = row["quality"]
            if mode == "standard":
                assert not status and not high
                continue
            assert status["bytes"] == sum(f["size"] for f in seq)
            assert status["high"] == high and status["standard"] == len(seq)-high
            assert not status["dropped"] and not status["fallback"]
            if mode == 'same':
                assert not high and status['supported'] <= status['examined']
                assert status['requested'] == status['examined']+status['expired']+status['unavailable']
                if name == 'neg04':
                    assert not status['supported']
            elif mode == "high":
                assert high == len(seq)
            else:
                assert seq[0]["quality"] == 72 and status["requests"] <= 5
                if name == "pos07":
                    assert status["requests"] and 0 < high < len(seq)
