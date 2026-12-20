"""Historical H09 frames through the real processor in disposable test workspaces.

The clock and byte source alone are controlled. Never call a live installation.
The published incident creation time is not the onset of visible smoke.
"""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_himawari, industry_himawari_reviews
from generic_agents.db import engine
from generic_agents.models import Job, Observation
from tests import test_fire_himawari as flow
from tests.test_setup_trial import _ok

PICKS = "f7b717608d7e015c7f84a788b07910e0eedf27d7ff2809d741d1925efe7e6f68"
SEGMENTS = "f06f32f94206a5ff7cbb32b6e8c70a3efd97fc40a548ad8d566480a643e931e9"
REFERENCE = "a28e464bcbf21e87b2029a85e0152c2b32be1487542f8f44fdfcf52e2c8a05d0"


def checked(path, expected):
    assert not path.is_symlink()
    data = path.read_bytes()
    assert sha256(data).hexdigest() == expected
    return data


@pytest.mark.skipif(not os.getenv("GA_H09_VICTORIA"), reason="Needs pinned public records in private storage")
@pytest.mark.parametrize("index", range(3))
def test_replay_grid_and_processing_without_creating_a_field_alarm(client, account, monkeypatch, tmp_path, index):
    root = Path(os.environ["GA_H09_VICTORIA"])
    point = json.loads(checked(root/"picks.json", PICKS))["picks"][index]
    records = json.loads(checked(root/"check.json", REFERENCE))["score"][point["key"]]
    pins = json.loads(checked(root/"segments.json", SEGMENTS))
    assert len(pins) == 114 and len(records) == 19 and all(not r.get("persistent") for r in records)
    app, ws = flow.smoke_app(client), account[2]
    url = flow.URL + "/" + app["id"] + "/observation-grants"
    site = _ok(client.post(url+"/monitoring-objects", json={"name": "维州 · " + point["location"]}))
    pair = _ok(client.post(url+"/himawari"))
    _ok(client.put(url, json=dict(pair, entity_id=site["id"], source="satellite",
                                  metric="thermal_anomaly", max_age_seconds=1800, bound=True, version=0,
                                  himawari=dict(latitude=point["lat"], longitude=point["lon"]))))
    route = url + "/himawari/reviews?include_recent=true&include_interrupted=true"
    clock = []
    calls = []
    history = []

    def local(t, segment, band):
        assert segment == 9 and t == slot
        name = f"HS_H09_{t:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S0910.DAT.bz2"
        calls.append((t, band, pins[name]))
        return checked(root/"hsd"/name, pins[name])

    monkeypatch.setattr(flow.worker, "fetch", local)
    for service in (flow.worker, industry_himawari, industry_himawari_reviews):
        monkeypatch.setattr(service, "now", lambda: clock[0])

    for slot_text, ref in zip(point["slots"], records, strict=True):
        assert slot_text == ref["slot"]
        slot = datetime.fromisoformat(slot_text)
        clock[:] = [slot + timedelta(minutes=13)]
        flow.due(ws)
        assert flow.worker.watch_once(ws)
        assert not flow.worker.watch_once(ws)
        assert [x[:2] for x in calls[-2:]] == [(slot, 7), (slot, 13)]
        with Session(engine()) as db:
            receipt = db.scalars(select(flow.Receipt).filter_by(workspace_id=ws, slot=slot)).one()
            assert receipt.data["pixel"] == point["pixel"]
            assert receipt.data["b07_sha256"] == calls[-2][2]
            assert receipt.data["b13_sha256"] == calls[-1][2]
            obs = db.get(Observation, receipt.observation_id)
            assert obs.observed_at == datetime.fromisoformat(ref["observed_at"])
            pair = obs.data["attributes"]
            for key in ("quality", "anomaly", "consecutive", "bt07_k", "bt13_k"):
                assert pair.get(key) == ref.get(key), (key, pair.get(key), ref.get(key))
            job = db.scalar(select(Job.id).filter_by(workspace_id=ws, idempotency_key="extract:" + obs.id))
        assert flow.process_once(job, workspace_id=ws, deliver=False)
        engine().dispose()
        inbox = _ok(client.get(route))
        assert inbox["pending"] == 0 and not inbox["items"]
        recent = inbox["recent"]
        assert len(recent) == int(ref["anomaly"] is True)
        interrupted = inbox["interrupted"]
        limited = bool(history and history[-1]["recent"] and ref["quality"] == "suspect")
        assert len(interrupted) == int(limited)
        if limited:
            hint, = interrupted
            assert hint["reason"] == "温度与周边对比结果不一致"
            assert hint["interrupted_at"] == ref["observed_at"]
            assert hint["observed_at"] == records[len(history)-1]["observed_at"]
            if os.getenv("GA_PLAYWRIGHT_PYTHON"):
                from tests.test_heat_review_browser import browser_rounds
                browser_rounds(app, account, monkeypatch, tmp_path,
                               lambda: _ok(client.get(route)), None, early=3)
        if recent:
            assert len(recent[0]["scans"]) == 1
            assert datetime.fromisoformat(recent[0]["observed_at"]) == datetime.fromisoformat(ref["observed_at"])
        history.append(dict(slot=slot_text, quality=pair["quality"], anomaly=pair.get("anomaly"),
                            recent=len(recent), interrupted=len(interrupted), pending=inbox["pending"]))
    assert sum(r["interrupted"] for r in history) == int(index == 2)
    assert len(calls) == 38 and flow.count(ws) == 19
    assert not _ok(client.get(url.rsplit("/", 1)[0] + "/alerts"))["items"]
    (tmp_path/"review.json").write_text(json.dumps(dict(field_evidence=False, blind=False, history=history)))
