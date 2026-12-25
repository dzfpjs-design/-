"""Two original camera receipts, deliberately processed in reverse capture order."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import models
from generic_agents.db import engine
from generic_agents.industry_worker import process_workspace
from generic_agents.worker import process_once
from tests import test_fire_continuity as continuity
from tests.test_fire_camera_pairs import command
from tests.test_setup_trial import _ok

station, stream = continuity.station, continuity.stream


@pytest.fixture
def late_pair(stream, station, client, monkeypatch):
    wid, observe = stream
    _, url, current, _, _ = station

    def queued():
        with Session(engine()) as db:
            return set(db.scalars(select(models.Job.id).filter_by(
                workspace_id=wid, kind='process_observation', status='queued')))

    # Defer only the fixture's immediate queue drain. Both exposures still go
    # through the watch, and both jobs run in the real observation worker.
    with monkeypatch.context() as pending:
        pending.setattr(continuity, 'process', lambda _: None)
        second = observe(0)
        second_job, = queued()
        first = observe(35, box=(.7, .1, .8, .2))
        first_job, = queued() - {second_job}
    assert first and second and first != second
    for job in (first_job, second_job):
        assert process_once(job_id=job, workspace_id=wid, kinds=['process_observation'], deliver=False)
        process_workspace(wid)
        if job == first_job:
            assert set(continuity.alarms(wid)) == {first}

    opening = continuity.alarms(wid)
    older, newer = opening[first], opening[second]
    assert len(opening) == 2 and older != newer
    path = url+'/tasks/'
    duty, other = ((client, current.staff) if _ok(client.get(path+newer))['can_handle']
                   else (current.staff, client))
    return duty, other, path, older, newer, first, second


def test_late_photo_does_not_reverse_ownership_or_merge_without_confirmation(late_pair, station):
    duty, other, base, older, newer, first, second = late_pair
    alerts = station[1]+'/alerts'
    path = base+newer+'/camera-pairs/'+older
    reverse = base+older+'/camera-pairs/'+newer
    for task, peer, direction in ((older, newer, 'next'), (newer, older, 'previous')):
        hint, = _ok(duty.get(base+task))['incident_evidence']['camera_pairs']
        assert (hint['peer'], hint['direction']) == (peer, direction)
        assert hint['capture_reversed'] is True and 34 <= hint['seconds'] <= 40
    view = _ok(duty.get(path))
    assert view == _ok(duty.get(reverse)) and view['capture_reversed'] is True
    assert [(r['task'], r['frame']) for r in view['items']] == [(older, first), (newer, second)]
    assert view['items'][0]['observed_at'] > view['items'][1]['observed_at']
    assert not view['decision'] and not view.get('dispatch')
    assert duty.get(base+older+'/frames/'+second).status_code == 404
    assert other.post(path, json=command(_ok(other.get(path)))).status_code == 403
    different = _ok(duty.post(path, json=command(view, 'different')))
    assert different['decision'] == 'different' and not different.get('dispatch')
    cleared = _ok(duty.post(reverse, json=command(different, 'undo')))
    assert not cleared['decision']
    marked = _ok(duty.post(reverse, json=command(cleared)))
    assert marked['decision'] == 'same' and marked['dispatch']['state'] == 'available'
    assert _ok(duty.get(alerts))['total'] == 2
    assert other.post(path, json=command(_ok(other.get(path)), 'join')).status_code == 403
    joined = _ok(duty.post(path, json=command(marked, 'join')))
    assert joined['dispatch']['state'] == 'joined'
    assert (joined['dispatch']['primary'], joined['dispatch']['secondary']) == (older, newer)
    engine().dispose()
    assert _ok(duty.get(reverse)) == joined and _ok(duty.get(alerts))['total'] == 1
    restored = _ok(duty.post(reverse, json=command(joined, 'split')))
    engine().dispose()
    assert _ok(duty.get(path)) == restored and restored['dispatch']['state'] == 'available'
    assert _ok(duty.get(alerts))['total'] == 2
    assert continuity.alarms(station[0]) == {first: older, second: newer}


def test_late_compare_expires_with_first_captured_frame(late_pair, monkeypatch):
    duty, _, base, older, newer, *_ = late_pair
    path = base+older+'/camera-pairs/'+newer
    initial = _ok(duty.get(path))
    assert len(initial['items']) == 2
    # The earlier exposure is over 300 seconds old. The later one is still fresh.
    monkeypatch.setattr(models.datetime, 'elapsed', 310)
    assert not _ok(duty.get(base+older))['incident_evidence'].get('camera_pairs')
    assert not _ok(duty.get(path))['items']
    assert duty.post(path, json=command(initial)).status_code == 409
