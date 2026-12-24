"""The time a thermal lead became available matters to a signed field check."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Observation
from tests import test_fire_himawari as h09
from tests.test_industry_fire import watch  # noqa: F401
from tests.test_industry_tasks import _command
from tests.test_setup_trial import _ok


def recent_slot():
    # Stay inside the real database session lifetime for both operators.
    # 09:00, 15:00, 21:00 or 03:00 in Zhangzhou avoids the twilight mask.
    wall = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return wall - timedelta(hours=(wall.hour-1) % 6)


@pytest.mark.parametrize("received_minute,signed_minute", [(13, 5), (15, 5), (18, 5), (13, 14)])
def test_heat_receipt_relative_to_first_field_signature(
        client, account, monkeypatch, request, received_minute, signed_minute):
    # Set the application clock before the two operators open the case.
    # No direct edits to the observation, field history or decision token.
    opened = recent_slot()
    h09.freeze_scans(monkeypatch, opened.isoformat())
    path, sign, submit, tick = request.getfixturevalue("watch")
    workspace = account[2]
    grants = path.rsplit("/tasks/", 1)[0] + "/observation-grants"
    sensor, = _ok(client.get(grants))["grants"]
    pair = _ok(client.post(grants + "/himawari"))
    _ok(client.put(grants, json=dict(
        **pair, entity_id=sensor["entity_id"], version=0, bound=True,
        source="satellite", metric="thermal_anomaly", threshold=None,
        himawari=h09.POINT, max_age_seconds=1800)))
    row = _ok(client.get(path))
    _ok(client.post(path + "/place", json=dict(
        **h09.POINT, version=row["version"], revision=0,
        request_id=str(uuid4()), reason="确认现场位置")))
    h09.simulate(monkeypatch)
    signed = opened + timedelta(minutes=signed_minute)
    received = opened + timedelta(minutes=received_minute)
    observed = opened + timedelta(minutes=3)

    def acquire():
        h09.freeze_scans(monkeypatch, received.isoformat())
        h09.due(workspace)
        assert h09.worker.watch_once(workspace)
        attributes = h09.verify_job(workspace)
        assert attributes["anomaly"] and attributes["consecutive"] == 1

    if received < signed:
        acquire()
    h09.freeze_scans(monkeypatch, signed.isoformat())
    submit("现场未见烟雾", findings={"field": "clear"})
    assert tick() and tick()
    actor, ready = sign()
    assert ready["coordination"]["stage"] == "decide"
    if received > signed:
        assert not any(i.get("satellite_received_at") for i in ready["incident_evidence"]["items"])
        acquire()

    engine().dispose()
    with Session(engine()) as db:
        task = db.get(IndustryTask, row["id"])
        assert task.created_at == opened
        report, = [h for h in task.history if h.get("findings", {}).get("field") == "clear"]
        assert datetime.fromisoformat(report["completed_at"]) == signed
        receipt, = db.scalars(select(h09.Receipt).filter_by(workspace_id=workspace))
        observation = db.get(Observation, receipt.observation_id)
        assert observation.observed_at == observed and observation.created_at == received
    latest = _ok(actor.get(path))
    evidence = latest["incident_evidence"]
    item, = [v for v in evidence["items"] if v.get("satellite_received_at")]
    assert datetime.fromisoformat(item["observed_at"]) == observed
    assert datetime.fromisoformat(item["satellite_received_at"]) == received
    assert evidence["fusion"]["conflict"] and "卫星热异常" not in evidence["fusion"]["sources"]
    card, = [c for c in evidence["fusion"]["channels"] if c["name"] == "卫星"]
    assert (card["label"] == "延后收到") == (received_minute >= 15)
    plan = evidence["fire"]
    assert "exclude" not in plan["choices"] and "recheck" in plan["choices"]
    if received < signed:
        assert plan["title"] == "请再次核查"
        return
    assert evidence["token"] != ready["incident_evidence"]["token"]
    assert plan["title"] == "收到新的异常线索"
    origin = (latest.get("object_record") or {}).get("origin_token")
    invalid = _command(latest, "advance", fire_action="exclude", note="现场无烟",
                       evidence_token=evidence["token"], **({"origin_token": origin} if origin else {}))
    assert actor.post(path, json=invalid).status_code == 409
    assert _ok(actor.get(path))["version"] == latest["version"]
