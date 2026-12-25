"""An interrupted night watch is a short, read-only comparison with fresh scans."""
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests import test_fire_himawari_reviews as heat
from tests.test_fire_himawari import Receipt, engine, worker, _ok

inbox = heat.inbox


def acquire(monkeypatch, scan, i, kind):
    original = worker.thermal_sample

    def sample(*args):
        raw = original(*args)
        if kind == 'limited':
            return replace(raw, cloud_masked=True)
        if kind == 'quiet':
            return replace(raw, grid={**raw.grid, raw.pixel: (289., 288.)})
        return raw

    with monkeypatch.context() as patch:
        patch.setattr(worker, 'thermal_sample', sample)
        result = scan(i)
        assert result.get('anomaly') is {'hot':True, 'limited':None, 'quiet':False}[kind]
        return result


def view(client, endpoint):
    return _ok(client.get(endpoint+'?include_recent=true&include_interrupted=true'))


@pytest.mark.parametrize('offsets', [(-59,59,59),(-59,-59,59)])
def test_cloud_revisit_needs_both_band_clocks_on_both_sides(client, monkeypatch, inbox, offsets):
    _, _, _, _, _, endpoint, scan, _, _ = inbox
    original = worker.thermal_sample
    for i,kind in enumerate(('hot','limited','hot')):
        with monkeypatch.context() as patch:
            def shifted(*args):
                raw = original(*args)
                return replace(raw,observed13_at=raw.observed_at+timedelta(seconds=offsets[i]))
            patch.setattr(worker,'thermal_sample',shifted)
            acquire(monkeypatch,scan,i,kind)
    engine().dispose()
    result = view(client,endpoint)
    latest, = result['recent']
    assert 'follow_up' not in latest and len(latest['scans'])==1
    assert not result['interrupted'] and not result['items']


@pytest.mark.parametrize('pattern', [('hot',), ('quiet','hot'), ('quiet','quiet'), ('limited','limited'),
                                     ('limited','quiet'), ('quiet','limited')])
def test_follow_up_keeps_interruption_distinct_from_a_new_run(client, monkeypatch, inbox, pattern):
    _, _, _, grants, body, endpoint, scan, read, clock = inbox
    first = scan(0)
    gap = acquire(monkeypatch, scan, 1, 'limited')
    for i, state in enumerate(pattern, 2):
        last = acquire(monkeypatch, scan, i, state)
    engine().dispose()
    result = view(client, endpoint)
    hot = pattern[-1] == 'hot'
    item, = result['recent' if hot else 'interrupted']
    assert not result['interrupted' if hot else 'recent']
    checks = item['follow_up']
    assert checks['previous_at'] == first['observed_at'] and checks['interrupted_at'] == gap['observed_at']
    assert tuple(r['state'] for r in checks['checks']) == pattern
    assert checks['checks'][-1]['observed_at'] == last['observed_at']
    assert item['observed_at'] == (last if hot else first)['observed_at']
    assert len(item['scans']) == 1
    if hot:
        assert last['consecutive'] == 1
    assert read() == dict(pending=0, items=[])
    assert client.post(endpoint+'/'+item['id'], json=dict(version=0, decision='verify')).status_code == 409
    assert view(client, endpoint) == result
    _ok(client.put(grants, json={**body, 'version':1, 'bound':False}))
    assert not any(view(client, endpoint).values())


@pytest.mark.parametrize('change', ['prior', 'cloud', 'skip', 'expired', 'beyond', 'failed'])
def test_stale_or_broken_chain_cannot_reuse_old_heat(client, monkeypatch, inbox, change):
    _, ws, _, _, _, endpoint, scan, _, clock = inbox
    scan(0)
    acquire(monkeypatch, scan, 1, 'limited')
    if change == 'skip':
        scan(3)
    else:
        acquire(monkeypatch, scan, 2, 'quiet')
        scan(3)
    if change in ('prior','cloud','failed'):
        with Session(engine()) as db, db.begin():
            rows = db.scalars(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot)).all()
            target = rows[0 if change == 'prior' else 1]
            if change == 'failed':
                db.get(heat.Observation, rows[2].observation_id).status = 'failed'
            else:
                target.data = dict(target.data, b13_sha256='0'*64)
    elif change == 'expired':
        clock[0] += timedelta(minutes=21)
    elif change == 'beyond':
        scan(4)
    result = view(client, endpoint)
    assert result['interrupted'] == []
    if change == 'expired':
        assert result['recent'] == []
    else:
        row, = result['recent']
        assert 'follow_up' not in row
        assert len(row['scans']) == (2 if change == 'beyond' else 1)
