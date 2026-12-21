"""A failed scan must not extend a prior heat run or accept a decision against it."""
from datetime import datetime, timedelta

import pytest

from generic_agents import industry_himawari as ahi
from tests.test_fire_hint_reporting import lead, station  # noqa: F401
from tests.test_fire_himawari import count, due, engine, verify_job, worker
from tests.test_fire_himawari_reviews import inbox  # noqa: F401
from tests.test_fire_satellite_check import arrive, register, schedule
from tests.test_setup_trial import _ok


def interrupt(monkeypatch, scan, index, problem=worker.ObservationInterrupted):
    def unavailable(*args):
        raise problem()
    with monkeypatch.context() as patch:
        patch.setattr(worker, 'thermal_sample', unavailable)
        scan(index, process=False)


def reviewed_outage(client, inbox, monkeypatch, problem=worker.ObservationInterrupted):
    _, ws, _, _, _, endpoint, scan, read, _ = inbox
    for i in range(3):
        scan(i)
    original, = read()['items']
    path = endpoint + '/' + original['id']
    _ok(client.post(path, json=dict(version=original['version'], decision='verify')))
    scan(3)
    previous, = read()['items']
    assert previous['id'] == original['id'] and previous['scans'] != original['scans']
    interrupt(monkeypatch, scan, 4, problem)
    assert count(ws) == 4
    engine().dispose()
    assert read() == dict(pending=0, items=[])
    assert client.post(path, json=dict(version=previous['version'], decision='known')).status_code == 409
    return previous


@pytest.mark.parametrize('problem,reason', [
    (worker.ObservationInterrupted, '卫星观测中断'), (worker.SolarInterference, '太阳干扰')])
def test_review_outage_history_and_new_episode(client, inbox, monkeypatch, problem, reason):  # noqa: F811
    _, ws, _, _, _, endpoint, scan, read, _ = inbox
    previous = reviewed_outage(client, inbox, monkeypatch, problem)
    url = endpoint + '?include_recent=true&include_interrupted=true'
    history, = _ok(client.get(url))['interrupted']
    assert history['reason'] == reason and 'version' not in history
    assert history['decision'] == 'verify' and history['reviewed_scans'] == previous['reviewed_scans']
    assert history['scans'] == previous['scans'] and history['interrupted_at'] > history['observed_at']
    schedule(ws, state='retry')
    assert _ok(client.get(url))['interrupted'] == [history]
    scan(5, process=False)
    assert _ok(client.get(url))['interrupted'] == [history]
    verify_job(ws)
    fresh = _ok(client.get(url))
    assert not fresh['interrupted'] and len(fresh['recent'][0]['scans']) == 1
    scan(6)
    scan(7)
    current, = read()['items']
    assert current['id'] != previous['id'] and current['decision'] is None


def test_cloud_after_review_keeps_original_vote_read_only(client, inbox, monkeypatch):  # noqa: F811
    from dataclasses import replace

    _, _, _, _, _, endpoint, scan, read, _ = inbox
    for n in range(3):
        scan(n)
    first, = read()['items']
    path = endpoint + '/' + first['id']
    _ok(client.post(path, json=dict(version=first['version'], decision='uncertain')))
    signed, = read()['items']
    sample = worker.thermal_sample
    with monkeypatch.context() as patch:
        patch.setattr(worker, 'thermal_sample', lambda *args: replace(sample(*args), cloud_masked=True))
        assert scan(3)['quality'] == 'possibly_obscured'
    engine().dispose()
    url = endpoint + '?include_recent=true&include_interrupted=true'
    limited = _ok(client.get(url))
    assert not limited['items'] and not limited['recent'] and limited['pending'] == 0
    prior, = limited['interrupted']
    assert prior['reason'] == '可能有云层遮挡' and 'version' not in prior
    assert prior['reviewed_scans'] == signed['scans'] and prior['decision'] == 'uncertain'
    assert client.post(path, json=dict(version=signed['version'], decision='known')).status_code == 409
    scan(4)
    fresh = _ok(client.get(url))
    assert not fresh['interrupted'] and len(fresh['recent'][0]['scans']) == 1


def test_short_run_is_read_only_during_outage(client, inbox, monkeypatch):  # noqa: F811
    _, _, _, _, _, endpoint, scan, _, _ = inbox
    scan(0)
    interrupt(monkeypatch, scan, 1)
    response = _ok(client.get(endpoint + '?include_recent=true&include_interrupted=true'))
    assert not response['recent'] and not response['items']
    history, = response['interrupted']
    assert len(history['scans']) == 1 and 'version' not in history


def test_camera_hint_schedules_new_scan_after_outage(client, station, lead, monkeypatch):  # noqa: F811
    ws, url, _, _, sensor = station
    _, _, read, _ = lead
    register(client, url, sensor)
    arrive(monkeypatch, ws)
    assert read()['related'][0]['kind'] == 'thermal'
    at = worker.now() + timedelta(minutes=10)
    monkeypatch.setattr(worker, 'now', lambda: at)
    monkeypatch.setattr(ahi, 'now', lambda: at)
    def acquire(index, process):
        due(ws)
        assert worker.watch_once(ws)
    interrupt(monkeypatch, acquire, 1)
    due_at = schedule(ws)
    context = read()
    row, = context['related']
    assert row['kind'] == 'gap' and '卫星观测中断' in row['text']
    assert datetime.fromisoformat(context['satellite_check']['next_attempt']) == due_at
    assert count(ws) == 1 and not _ok(client.get(url + '/tasks'))['items']
