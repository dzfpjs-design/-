"""Run one opened archive photo over a local H.264 camera path. No field traffic."""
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

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents import industry_video_worker as worker
from generic_agents.industry_worker import process_workspace
from generic_agents.worker import process_once
from scripts.fire_review_local import LocalReview, PINS
from scripts.fire_wire_probe import ENCODER
from tests.test_fire_gateway_burst import devices
from tests.test_fire_parallel_browser import PHOTO, BOX
from tests.test_fire_parallel_review import fail, records
from tests.test_fire_review import _endpoint
from tests.test_fire_rtsp_duty import gateway, connect
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


@pytest.mark.skipif(not os.getenv("GA_REVIEW_RTSP"), reason="requires local RTSP relay, CPU models and archive")
def test_authorized_h264_photo_over_loopback(client, account, monkeypatch, tmp_path):
    source = Path(os.environ["GA_STREAM_HISTORY"])/"复核画面"/(PHOTO+".jpg")
    assert sha256(source.read_bytes()).hexdigest() == PHOTO
    model = LocalReview(os.environ["GA_REVIEW_INTERPRETER"], os.environ["GA_REVIEW_OPEN_ROOT"],
                        os.environ["GA_REVIEW_BUNDLE"], os.environ["GA_REVIEW_LIBRARIES"].split(os.pathsep))
    assert tuple(worker.models()) == PINS
    clip = tmp_path/"input.mkv"
    subprocess.run([os.environ["GA_FIRE_ENCODER"], "-nostdin", "-loglevel", "error",
                    "-loop", "1", "-framerate", "5", "-i", str(source), "-t", "5",
                    *ENCODER, str(clip)], check=True, timeout=30)
    received, jobs = [], []
    infer = worker.infer

    def observe(batch, *args, **kwargs):
        results = infer(batch, *args, **kwargs)
        for (_, jpeg), (pts, ordinal), result in zip(batch, batch.media, results, strict=True):
            received.append(dict(sha=sha256(jpeg).hexdigest(), category=result["category"],
                                 pts_us=pts, ordinal=ordinal,
                                 score=result["smoke_probability"], other=result["secondary_score"],
                                 issue=result.get("observation_issue"), alarm=result["alarm"]))
        return results

    monkeypatch.setattr(worker, "infer", observe)
    monkeypatch.setattr(worker, "_blocked", fail)
    for station in _station(client, account):
        wid, url, current, change, _ = station
        _ok(change("stop"))
        subject, _ = next(devices(client, url))
        with ExitStack() as stack:
            api, rtsp, names, pubs = gateway(stack, [clip], tmp_path, passthrough=True)
            monkeypatch.setenv("GA_MEDIA_ALLOWED_ORIGINS", api+","+rtsp)
            monkeypatch.setattr(settings(), "media_allowed_origins", api+","+rtsp)
            connect(client, url, [subject], names, api, rtsp)
            lane = model.lane(wid)
            stack.callback(lane.close)
            offer = lane.offer

            def record(*args):
                future = offer(*args)
                if future:
                    jobs.append(future)
                return future

            monkeypatch.setattr(lane, "offer", record)
            pool = stack.enter_context(ThreadPoolExecutor(1))
            reader = pool.submit(worker.watch_once, wid, review_lane=lane)
            until = time.monotonic()+80
            while not reader.done():
                assert time.monotonic() < until and pubs[0].poll() is None
                if process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
                    process_workspace(wid)
                time.sleep(.15)
            assert reader.result()
        engine().dispose()
        path = _endpoint(url, current)
        frames = _ok(client.get(path+"?view=hints"))["frames"]
        with Session(engine()) as db:
            stored = [f.data["sha"] for f in db.scalars(select(FireFrame).filter_by(workspace_id=wid))]
        outcomes = [job.result() for job in jobs]
        summary = dict(field_evidence=False, original=PHOTO, frames=received, stored=stored, outcomes=outcomes,
                       cues=[f.get("review_cue") for f in frames], alerts=_ok(client.get(url+"/alerts"))["total"])
        Path(os.environ["GA_REVIEW_RTSP"]).write_text(json.dumps(summary, allow_nan=False))
        assert len(received) > 5 and stored and set(stored) <= {r["sha"] for r in received}
        assert PHOTO not in stored
        assert not current()["issue"] and not current()["streaming"]
        assert outcomes == ["saved"] and records()[0] == 1
        frame, = [f for f in frames if f.get("review_cue")]
        photo = client.get(path+"/hint/"+frame["id"])
        assert photo.status_code == 200 and sha256(photo.content).hexdigest() in stored
        from generic_agents.smoke_sequence import _aligned
        assert _aligned(BOX, frame["review_cue"], .5) and not frame["label"]
        assert summary["alerts"] == 0
