"""Restoring an overdue alarm must notify again without moving its deadline."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import models
from generic_agents.db import engine
from generic_agents.industry_task_models import IndustryIncident
from generic_agents.industry_worker import process_workspace
from tests import test_fire_joint_dispatch as dispatch
from tests.test_setup_trial import _ok


pair, station, stream = dispatch.pair, dispatch.station, dispatch.stream


def test_each_restoration_reopens_one_reminder_and_keeps_prior_escalations(pair, station):
    duty, _, base, _, newer, *_ = pair
    wid, url = station[:2]
    original = _ok(duty.get(base + newer))['alert']
    models.datetime.elapsed = 175
    process_workspace(wid)
    first = _ok(duty.get(base + newer))['alert']
    assert first['escalated'] and not first.get('restored_at')
    path, view = dispatch.mark(pair)
    versions = []
    for offset in (180, 190):
        joined = _ok(duty.post(path, json=dispatch.command(view, 'join')))
        assert newer not in {item['id'] for item in _ok(duty.get(url + '/alerts'))['items']}
        models.datetime.elapsed = offset
        command = dispatch.command(joined, 'split')
        view = _ok(duty.post(path, json=command))
        assert _ok(duty.post(path, json=command)) == view
        latest = _ok(duty.get(url + '/alerts'))['recent']
        assert latest['id'] == newer
        restored = latest['alert']
        assert restored['restored_at'] and not restored['escalated']
        assert restored['started_at'] == original['started_at']
        assert restored['deadline_at'] == original['deadline_at']
        versions.append(restored['split_version'])
        assert versions.count(restored['split_version']) == 1
        process_workspace(wid)
        process_workspace(wid)
        alert = _ok(duty.get(base + newer))['alert']
        assert alert['escalated'] and alert['split_version'] == versions[-1]
        assert alert['deadline_at'] == original['deadline_at']
        events = [event['label'] for event in alert['timeline']]
        assert events.count('恢复独立处置') == len(versions)
        assert sum(label.endswith('超时升级') for label in events) == 1 + len(versions)
    with Session(engine()) as db:
        incident = db.scalar(select(IndustryIncident).filter_by(workspace_id=wid, task_id=newer))
        assert len(incident.escalations) == 3
        receipts = list(db.scalars(select(models.Audit).filter_by(
            workspace_id=wid, action='industry.alert.escalated', object_id=newer).order_by(models.Audit.created_at)))
        assert [entry.data.get('split_version') for entry in receipts] == [None, *versions]
        assert all(entry.data['due_at'] == original['deadline_at'] for entry in receipts)
