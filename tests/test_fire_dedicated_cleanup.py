"""Temporary alarm images are still purged when readers run separately."""
from datetime import timedelta
import time
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_onset, industry_video_worker as video, industry_worker as business
from generic_agents.db import engine
from generic_agents.models import now
from tests.test_fire_alarm_window import _book, _replay, _start
from tests.test_fire_alert_display import _first
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok


def test_dedicated_cleanup_keeps_review_and_recovers_after_rollback(client, station, monkeypatch):
    wid, url, current = _start(client, station)
    _replay(monkeypatch)
    assert video.watch_once(wid)
    process(wid)
    _, _, root = _book(client, url, current, _first(client, url)['task_id'])
    version = _ok(client.get(root))['version']
    _ok(client.post(root, json=dict(version=version, request_id=str(uuid4()), index=0, label='clear')))

    def run_once():
        business.run(wid, dedicated_video=True, once=True)

    monkeypatch.setattr(video, 'kick', lambda *a, **kw: pytest.fail('Dedicated camera was claimed'))
    run_once()
    assert client.get(root + '/0').status_code == 200
    with Session(engine()) as db, db.begin():
        record = db.scalars(select(fire_onset.FireWindow).filter_by(workspace_id=wid)).one()
        identity, review = record.id, record.data
        assert review['marks'] and record.images
        record.expires_at = now() - timedelta(seconds=1)

    expire = fire_onset.expire
    attempted = []

    def fail_after_delete(db, workspace):
        expire(db, workspace)
        attempted.append(workspace)
        raise RuntimeError('interrupted')

    with monkeypatch.context() as patch:
        patch.setattr(fire_onset, 'expire', fail_after_delete)
        run_once()
    assert attempted == [wid]
    with Session(engine()) as db:
        assert db.get(fire_onset.FireWindow, identity).images

    run_once()
    with Session(engine()) as db:
        record = db.get(fire_onset.FireWindow, identity)
        assert record.images is None and record.expires_at is None
        assert record.data == review


@pytest.mark.parametrize('dedicated', [True, False])
def test_cleanup_follows_alerts_and_only_runs_periodically(monkeypatch, dedicated):
    wid = str(uuid4())
    calls = []
    clock = 0

    def cycle(scope, **options):
        calls.append(('alerts', scope, clock))
        return True

    def sleep(delay):
        nonlocal clock
        assert delay == .25
        if clock == 30:
            raise KeyboardInterrupt
        clock = {0: 1, 1: 29, 29: 30}[clock]

    monkeypatch.setattr(business, 'cycle', cycle)
    monkeypatch.setattr(business, '_expire_alarm_photos', lambda scope: calls.append(('purge', scope, clock)))
    monkeypatch.setattr(time, 'monotonic', lambda: clock)
    monkeypatch.setattr(time, 'sleep', sleep)
    with pytest.raises(KeyboardInterrupt):
        business.run(wid, dedicated_video=dedicated)
    expected = []
    for tick in (0, 1, 29, 30):
        expected.append(('alerts', wid, tick))
        if dedicated and tick in (0, 30):
            expected.append(('purge', wid, tick))
    assert calls == expected
