"""Exercise the existing review UI with a real French archive frame and a real CPU localizer."""

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
import uvicorn

from generic_agents.api import app
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents import industry_video_worker as worker
from scripts.fire_review_local import LocalReview, PINS
from tests.test_fire_continuous_watch import start
from tests.test_fire_parallel_review import one, records, fail
from tests.test_fire_review import _endpoint
from tests.test_industry_video import _station, process
from tests.test_setup_trial import _ok

PHOTO = "90b9d7e6018717e60f76a85e2c85907f6be47b4ae52d0a07b8d7db429554cad1"
BOX = [0.07076168432831764, 0.5681885778903961, 0.09745263680815697, 0.5876973569393158]


@pytest.mark.skipif(not os.getenv("GA_STREAM_HISTORY"), reason="requires open camera archive and local CPU bundle")
def test_continuous_commit_reopen_label_without_inheriting_model_box(client, account, monkeypatch):
    path = Path(os.environ["GA_STREAM_HISTORY"])/"复核画面"/(PHOTO+".jpg")
    raw = path.read_bytes()
    assert sha256(raw).hexdigest() == PHOTO
    model = LocalReview(os.environ["GA_REVIEW_INTERPRETER"], os.environ["GA_REVIEW_OPEN_ROOT"],
                        os.environ["GA_REVIEW_BUNDLE"], os.environ["GA_REVIEW_LIBRARIES"].split(os.pathsep))
    assert tuple(worker.models()) == PINS
    for station in _station(client, account):
        wid, current, _ = start(client, station)
        url = station[1]
        endpoint = _endpoint(url, current)
        lane = model.lane(wid)
        futures = []
        offer = lane.offer

        def record(*args):
            futures.append(offer(*args))

        def read(g, c, deadline, permit, submit):
            permit()
            submit(one(raw))
            assert len(futures) == 1 and futures[0] is not None
            process(wid)
            assert futures[0].result(timeout=25) == "saved"

        monkeypatch.setattr(worker, "read_segment", read)
        monkeypatch.setattr(worker, "_blocked", fail)
        monkeypatch.setattr(lane, "offer", record)
        try:
            assert worker.watch_once(wid, review_lane=lane)
        finally:
            lane.close()
        engine().dispose()
        assert records() == (1, 1)
        pending, = _ok(client.get(endpoint+"?view=hints"))["frames"]
        assert pending["review_cue"] == BOX and not pending["label"] and "region" not in pending
        assert current.staff.get(endpoint+"/hint/"+pending["id"]).status_code == 403

        def reopen(box):
            subprocess.run([sys.executable, "-m", "tests.test_fire_review_cue_browser", "--reopen"],
                           env={**os.environ, "GA_STORAGE_DIR": str(settings().storage_dir)},
                           input=json.dumps([account, endpoint, pending["id"], box, PHOTO]),
                           text=True, check=True, timeout=45)

        reopen(BOX)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning",
                                               lifespan="off", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = "http://127.0.0.1:"+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), "allowed_origins", site)
            desk = f"{site}/setup/?view=industry&instance={url.split('/')[-1]}&workspace={wid}"
            args = [desk, account[0], account[1], pending["id"], BOX]
            browser = Path(__file__).with_name("test_fire_review_cue_browser.py")
            subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"], str(browser), "--parallel"],
                           input=json.dumps(args), text=True, check=True, timeout=80)
        finally:
            server.should_exit = True
            thread.join(5)
        engine().dispose()
        reopen(None)
        with Session(engine()) as db:
            saved = db.get(FireFrame, pending["id"])
            assert saved.data["sha"] == PHOTO and saved.label == "smoke" and not saved.task_id
            assert "region" not in saved.data
            assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
        assert not _ok(client.get(url+"/tasks"))["items"]
        assert not _ok(client.get(url+"/alerts"))["total"]
