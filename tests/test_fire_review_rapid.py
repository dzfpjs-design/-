"""Disposable database and loopback H.264 transport. One public photo, no field traffic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_dispatch import IndustryDispatch
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_worker import process_workspace
from generic_agents.smoke_sequence import _aligned, _box
from generic_agents.worker import process_once
from scripts.fire_wire_probe import ENCODER
from tests.test_fire_gateway_burst import devices
from tests.test_fire_parallel_review import fail, records
from tests.test_fire_review import _endpoint
from tests.test_fire_rtsp_duty import connect, gateway
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def _workload(wid):
    with Session(engine()) as db:
        return tuple(set(db.scalars(select(kind.id).where(kind.workspace_id == wid)))
                     for kind in (IndustryTask, IndustryDispatch))


@pytest.mark.skipif(not os.getenv("GA_RAPID_RESULT"), reason="requires local relay, camera models and pinned photo")
def test_weak_location_on_authorized_loopback(client, account, monkeypatch, tmp_path):
    from generic_agents.fire_rapid_review import PINS, RapidReview

    source = Path(os.environ["GA_RAPID_PHOTO"])
    original = os.environ["GA_RAPID_PHOTO_SHA"]
    expected = _box(json.loads(os.environ["GA_RAPID_BOX"]))
    assert expected and source.is_file() and sha256(source.read_bytes()).hexdigest() == original
    assert tuple(worker.models()) == tuple(PINS)
    output = Path(os.environ["GA_RAPID_RESULT"])
    assert not output.exists() and not output.is_symlink()
    clip = tmp_path/"rapid.mkv"
    # Pad the bottom or right edge by one pixel when needed for 4:2:0.
    subprocess.run([os.environ["GA_FIRE_ENCODER"], "-nostdin", "-loglevel", "error",
                    "-loop", "1", "-framerate", "5", "-i", str(source), "-t", "5",
                    "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", *ENCODER, str(clip)],
                   check=True, timeout=30)
    received, jobs, durations = [], [], []
    infer = worker.infer

    def observe(batch, *args, **kwargs):
        before = time.monotonic()
        results = infer(batch, *args, **kwargs)
        durations.append(round(1000*(time.monotonic()-before), 2))
        for (_, jpeg), (pts, ordinal), result in zip(batch, batch.media, results, strict=True):
            received.append(dict(sha=sha256(jpeg).hexdigest(), category=result["category"],
                                 pts_us=pts, ordinal=ordinal, score=result["smoke_probability"],
                                 other=result["secondary_score"], issue=result.get("observation_issue"),
                                 visibility=result.get("visibility"), alarm=result["alarm"],
                                 box=result.get("box"), second_box=result.get("secondary_box")))
        return results

    monkeypatch.setattr(worker, "infer", observe)
    monkeypatch.setattr(worker, "_blocked", fail)
    for station in _station(client, account):
        wid, url, current, change, _ = station
        _ok(change("stop"))
        subject, _ = next(devices(client, url))
        before = _workload(wid)
        with RapidReview(os.environ["GA_REVIEW_INTERPRETER"], os.environ["GA_RAPID_WEIGHT"]) as model:
            with ExitStack() as stack:
                api, rtsp, names, senders = gateway(stack, [clip], tmp_path, passthrough=True)
                monkeypatch.setenv("GA_MEDIA_ALLOWED_ORIGINS", api+","+rtsp)
                monkeypatch.setattr(settings(), "media_allowed_origins", api+","+rtsp)
                channel = connect(client, url, [subject], names, api, rtsp)[subject]
                lane = model.lane(wid)
                stack.callback(lane.close)
                offer = lane.offer

                def submit(*args):
                    future = offer(*args)
                    if future is not None:
                        jobs.append(future)
                    return future

                monkeypatch.setattr(lane, "offer", submit)
                pool = stack.enter_context(ThreadPoolExecutor(1))
                reader = pool.submit(worker.watch_once, wid, review_lane=lane)
                limit = time.monotonic()+85
                while not reader.done():
                    assert time.monotonic() < limit and senders[0].poll() is None
                    if process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
                        process_workspace(wid)
                    time.sleep(.12)
                assert reader.result()
            metrics = model.snapshot()
        # The last batch may have committed just as the read ended.
        while process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
            process_workspace(wid)
        process_workspace(wid)
        engine().dispose()
        path = _endpoint(url, current)
        hints = _ok(client.get(path+"?view=hints"))["frames"]
        outcomes = [future.result() for future in jobs]
        with Session(engine()) as db:
            stored = {f.id:f.data["sha"] for f in db.scalars(select(FireFrame).filter_by(workspace_id=wid))}
            saved = {f.id:f.data["local_location"]["box"] for f in db.scalars(
                select(FireFrame).filter_by(workspace_id=wid)) if f.data.get("local_location")}
        summary = dict(field_evidence=False, acceptance=False, training=False, original=original,
                       frames=received, batch_ms=durations, stored=list(stored.values()), metrics=metrics,
                       hints=len(hints), outcomes=outcomes, locations=len(saved),
                       alerts=_ok(client.get(url+"/alerts"))["total"], revoked=False)
        try:
            assert len(received) > 5 and set(stored.values()) <= {r["sha"] for r in received}
            assert original not in stored.values() and not any(r["alarm"] for r in received)
            assert not current()["issue"] and not current()["streaming"]
            assert outcomes == ["saved"] and len(saved) == records()[0] == 1
            assert summary["alerts"] == 0 and before == _workload(wid)
            frame, = [item for item in hints if item["id"] in saved]
            assert not frame["label"] and "local_location" not in frame
            assert frame["review_cue"] == saved[frame["id"]]
            assert _aligned(expected, frame["review_cue"], .5)
            link = path+"/hint/"+frame["id"]
            photo = client.get(link)
            assert photo.status_code == 200 and sha256(photo.content).hexdigest() == stored[frame["id"]]
            assert current.staff.get(link).status_code == 403
            engine().dispose()
            restored, = [item for item in _ok(client.get(path+"?view=hints"))["frames"]
                         if item["id"] == frame["id"]]
            assert restored["review_cue"] == frame["review_cue"] and client.get(link).content == photo.content
            summary.update(cue=frame["review_cue"], original_verified=True, reloaded=True)
            row, = [c for c in _ok(client.get("/api/media/channels")) if c["id"] == channel]
            disabled = _ok(client.post("/api/media/channels/"+channel+"/disable",
                                       json={"version":row["version"]}))
            assert disabled["status"] == "disabled"
            engine().dispose()
            assert client.get(link).status_code in (403, 404, 409)
            assert client.get(path+"?view=hints").status_code in (403, 404, 409)
            with Session(engine()) as db:
                saved_frame = db.get(FireFrame, frame["id"])
                assert saved_frame.task_id is None and saved_frame.label is None
                assert saved_frame.data["local_location"]["box"] == frame["review_cue"]
            assert before == _workload(wid)
            summary.update(revoked=True, new_tasks=0, new_dispatches=0)
        finally:
            with open(output, "x", opener=lambda p, flags:os.open(p, flags, 0o600)) as target:
                json.dump(summary, target, allow_nan=False)
