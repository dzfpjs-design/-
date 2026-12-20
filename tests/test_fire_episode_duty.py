"""Isolated duty workload from two time-verified historical camera archives."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import time

import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from generic_agents import models, media_monitor, industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, VideoReadReservation
from generic_agents.worker import process_once
from scripts.fire_projectx_clock import read
from tests.test_fire_continuity import alarms
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok

CLOCKS = "2e37233275543cca157e48373c2a25bdc53a9f4d6b85edb83ebf24a75ac8ac91"
DIRECTORIES = {
    "fog05": "20240712_sclm-s-mobo-c_Q7",
    "clear10": "20240723_stgo-w-mobo-c_Q6",
}


@pytest.mark.skipif(
    not os.getenv("GA_FIRE_EPISODE"),
    reason="Needs pinned local control images and both detectors",
)
@pytest.mark.parametrize("name", tuple(DIRECTORIES))
def test_duty_over_full_control(name, client, account, monkeypatch, tmp_path):
    run_duty(name, client, account, monkeypatch, tmp_path)


def run_duty(name, client, account, monkeypatch, tmp_path, *, visit=None):
    manifest = read(Path(os.environ["GA_FIRE_EPISODE"]) / "clocks.json", CLOCKS)
    assert not manifest["acceptance"] and not manifest["field_evidence"]
    frames = manifest["clips"][name]
    assert len(frames) == 180
    if visit:
        assert name == "clear10"
        frames = frames[168:177]
    folder = (
        Path(os.environ["GA_FIRE_RESEARCH"])
        / "早期烟羽白化-1218"
        / "fog"
        / DIRECTORIES[name]
    )
    # Only differences of printed times are used. No claim about clock zones
    # or current network latency. Leave the historical station unattended.
    start = datetime(2024, 7, 1, 0, 0, tzinfo=timezone.utc)
    if visit:
        # Login and acceptance use database wall time. End at the real clock
        # while preserving all original observed intervals in this short window.
        start = datetime.now(timezone.utc) - timedelta(seconds=frames[-1]["seconds"])
    at = start

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz)

    monkeypatch.setattr(models, "datetime", Clock)
    monkeypatch.setattr(media_monitor, "clock", lambda db: models.now())
    for station in _station(client, account):
        wid, url, current, _, _ = station
        receipt = {}
        saved = {}
        plan = []
        touched = set()

        def capture(*args):
            return [(at, photo)]

        monkeypatch.setattr(video, "capture", capture)
        for i, meta in enumerate(frames, start=168 if visit else 0):
            assert meta["i"] == i
            path = folder / f"{i}.jpg"
            assert not path.is_symlink()
            photo = path.read_bytes()
            assert sha256(photo).hexdigest() == meta["jpeg"]
            at = start + timedelta(seconds=meta["seconds"])
            began = time.monotonic()
            assert video.watch_once(wid), i
            info = current()
            assert not info["issue"], (i, info.get("issue"))
            latest = info["latest"]
            assert latest["count"] == 1 and datetime.fromisoformat(latest["at"]) == at
            assert not latest["degraded"]
            signal = latest.get("signal")
            if signal:
                assert process_once(
                    workspace_id=wid, kinds=["process_observation"], deliver=False
                )
                receipt[signal] = i
            process_workspace(wid)
            linked = alarms(wid)
            new = set(linked) - touched
            assert len(new) <= 1 and new <= set(receipt)
            case = None
            if new:
                (key,) = new
                task = linked[key]
                case = saved.setdefault(task, len(saved) + 1)
                assert receipt[key] == i
                frame = client.get(f"{url}/tasks/{task}/frames/{key}")
                assert frame.status_code == 200 and frame.content == photo
                touched.add(key)
            row = dict(
                i=i,
                seconds=meta["seconds"],
                alarm=latest["alarm"],
                recorded=bool(signal),
                score=latest["score"],
                case=case,
                tasks=len(saved),
                ms=round((time.monotonic() - began) * 1000),
            )
            plan.append(row)
            if i % 10 == 0 or new:
                print(name, i, len(touched), len(saved), flush=True)
            with (tmp_path / "arrivals.jsonl").open("a") as out:
                print(json.dumps(row), file=out)
        engine().dispose()
        assert set(alarms(wid)) == touched and touched
        tasks = _ok(client.get(url + "/tasks"))["items"]
        assert set(saved) == {r["id"] for r in tasks}
        with Session(engine()) as db:
            assert db.scalar(
                select(func.count())
                .select_from(VideoReadReservation)
                .filter_by(workspace_id=wid)
            ) == len(plan)
            assert all(db.get(IndustryTask, k).urgent for k in saved)
            escalations = list(
                db.scalars(
                    select(Audit.object_id).filter_by(
                        workspace_id=wid, action="industry.alert.escalated"
                    )
                )
            )
            assert set(escalations) <= set(saved) and len(set(escalations)) == len(
                escalations
            )
        if not visit:
            # Count original alarm frames, issued reports, and operator cases
            # separately. A lower duty load must not hide another location.
            groups = {
                "fog05": [(169,), (172,), (178,)],
                "clear10": [
                    (82,),
                    (88,),
                    (93, 96),
                    (110,),
                    (117,),
                    (142,),
                    (158,),
                    (160,),
                    (168, 172, 176),
                ],
            }[name]
            actual = [
                tuple(r["i"] for r in plan if r["case"] == index)
                for index in range(1, len(saved) + 1)
            ]
            assert actual == groups
            assert sum(r["alarm"] for r in plan) == {"clear10": 19, "fog05": 8}[name]
            assert sorted(saved[k] for k in escalations) == list(
                range(1, 10 if name == "clear10" else 3)
            )
        result = dict(
            name=name,
            frames=plan,
            signals=len(touched),
            tasks=len(saved),
            escalated=[saved[k] for k in escalations],
            acceptance=False,
            field_evidence=False,
        )
        (tmp_path / "work.json").write_text(json.dumps(result))
        if visit:
            (task,) = saved
            issued = {
                entry["i"]: entry["jpeg"]
                for entry in frames
                if entry["i"] in (168, 172, 176)
            }
            assert [r["i"] for r in plan if r["case"]] == list(issued)
            visit(station, task, list(issued.values()))
