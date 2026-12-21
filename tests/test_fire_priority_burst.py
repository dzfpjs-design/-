"""Scheduling tests only. The database-backed alert tests exercise claim and delivery."""
from collections import deque
from types import SimpleNamespace
import time

import pytest

from generic_agents import fire_notice, industry_himawari_worker, industry_video_worker
from generic_agents import industry_worker as alerts, worker, workspace_observation_intake as intake


@pytest.fixture
def queue(monkeypatch):
    q = SimpleNamespace(now=0., due=deque(), log=[], fail=set(), blocked=set(),
                        query_seconds=0., seconds=0., ordinary=False)

    def pending(workspace):
        assert workspace == 'forest'
        q.now += q.query_seconds
        return q.due[0] if q.due else None

    def process(*, workspace_id, kinds, deliver, job_id=None):
        assert workspace_id == 'forest' and deliver is False
        if job_id is None:
            assert kinds == ['process_observation', 'process_local_observation',
                             'process_reported_observation']
            q.log.append('fifo')
            return q.ordinary
        assert kinds == ['process_observation'] and job_id == q.due[0]
        q.log.append(job_id)
        if job_id in q.blocked:
            return False
        q.due.popleft()
        if job_id in q.fail:
            raise RuntimeError('connection lost after claim')
        q.now += q.seconds
        return True

    def publish(workspace):
        assert workspace == 'forest'
        q.log.append('publish')
        return 0

    monkeypatch.setattr(intake, 'workspace', lambda name: name)
    monkeypatch.setattr(intake, 'deliver_pending', lambda name: q.log.append('deliver'))
    monkeypatch.setattr(fire_notice, 'pending_job', pending)
    monkeypatch.setattr(worker, 'process_once', process)
    monkeypatch.setattr(alerts, 'process_workspace', publish)
    monkeypatch.setattr(industry_video_worker, 'handoff_due', lambda name: False)
    monkeypatch.setattr(industry_video_worker, 'kick', lambda name, once: ())
    monkeypatch.setattr(industry_himawari_worker, 'kick', lambda name: None)
    monkeypatch.setattr(time, 'monotonic', lambda: q.now)
    return q


def test_priority_burst_publishes_first_then_batches_with_one_fifo_turn(queue):
    queue.due.extend(range(1, 296))
    limit = alerts._ALARM_BURST_LIMIT
    assert 1 < limit < len(queue.due)
    assert alerts.cycle('forest')
    assert queue.log == [1, 'publish', *range(2, limit + 1), 'publish', 'fifo', 'deliver']
    assert queue.due[0] == limit + 1
    queue.log.clear()
    assert alerts.cycle('forest')
    assert queue.log[:2] == [limit + 1, 'publish']
    assert queue.log.count('fifo') == 1


def test_slow_inference_finishes_current_job_without_claiming_more(queue):
    queue.due.extend([1, 2, 3])
    queue.seconds = alerts._ALARM_BURST_SECONDS * 2
    assert alerts.cycle('forest')
    assert queue.log == [1, 'publish', 2, 'publish', 'fifo', 'deliver']
    assert list(queue.due) == [3]


def test_slow_priority_lookup_does_not_start_an_extra_lease(queue):
    queue.due.extend([1, 2])
    queue.query_seconds = alerts._ALARM_BURST_SECONDS * 2
    assert alerts.cycle('forest')
    assert queue.log == [1, 'publish', 'fifo', 'deliver']
    assert list(queue.due) == [2]


def test_interrupted_job_does_not_lose_previous_or_block_next_alarm(queue):
    queue.due.extend([1, 2, 3, 4])
    queue.fail.add(3)
    assert alerts.cycle('forest')
    assert queue.log == [1, 'publish', 2, 3, 4, 'publish', 'fifo', 'deliver']
    # Only a fresh admission from the durable queue may retry this job.
    queue.fail.clear()
    queue.due.append(3)
    queue.log.clear()
    assert alerts.cycle('forest')
    assert queue.log == [3, 'publish', 'fifo', 'deliver']


def test_locked_head_yields_to_fifo_and_rechecks_on_next_short_poll(queue):
    queue.due.append(1)
    queue.blocked.add(1)
    assert alerts.cycle('forest')
    assert queue.log == [1, 'fifo', 'publish']
    queue.blocked.clear()
    queue.log.clear()
    assert alerts.cycle('forest')
    assert queue.log == [1, 'publish', 'fifo', 'deliver']


def test_idle_and_ordinary_schedule_remains_unchanged(queue):
    assert not alerts.cycle('forest')
    assert queue.log == ['fifo', 'publish']
    queue.ordinary = True
    queue.log.clear()
    assert alerts.cycle('forest')
    assert queue.log == ['fifo', 'publish', 'deliver']


def test_dedicated_readers_keep_alarm_delivery_without_claiming_cameras(queue, monkeypatch):
    def unexpected(*args, **kw):
        pytest.fail('The business worker competed with its dedicated readers')
    monkeypatch.setattr(industry_video_worker, 'kick', unexpected)
    monkeypatch.setattr(industry_video_worker, 'handoff_due', unexpected)
    monkeypatch.setattr(industry_himawari_worker, 'kick', lambda name: queue.log.append('satellite'))
    queue.due.append('urgent')
    assert alerts.cycle('forest', dedicated_video=True)
    assert queue.log == ['urgent', 'publish', 'fifo', 'deliver', 'satellite']
