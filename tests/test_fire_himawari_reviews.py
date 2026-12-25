"""Test the review inbox without reaching NOAA or connecting to a live workspace."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_himawari_reviews as reviews
from generic_agents.api import app as application
from generic_agents.models import Audit
from tests.test_fire_himawari import (Receipt, Observation, setup_watch, simulate, now, worker, due,
                                      verify_job, engine, _ok, process_app, place_fire)
from tests.test_industry_tasks import _operator


@pytest.fixture()
def inbox(client, monkeypatch):
    app, ws, sensor, grants, body = setup_watch(client)
    simulate(monkeypatch)
    endpoint = grants+'/himawari/reviews'
    base = now().replace(hour=15, minute=0, second=0, microsecond=0)-timedelta(days=1)
    # Pin the test-only acquisition clock to a night overpass, away from twilight.
    clock = [base]
    for service in (worker, reviews):
        monkeypatch.setattr(service, 'now', lambda: clock[0])

    def scan(i, *, process=True):
        clock[0] = base+timedelta(minutes=13+10*i)
        due(ws)
        assert worker.watch_once(ws)
        if process:
            return verify_job(ws)

    def read():
        reply = client.get(endpoint)
        assert 'no-store' in reply.headers['cache-control']
        return _ok(reply)

    return app, ws, sensor, grants, body, endpoint, scan, read, clock


def test_review_persists_with_its_original_scans_and_never_sends_alarm(client, inbox):
    app, ws, sensor, grants, body, endpoint, scan, read, _ = inbox
    for i in range(2):
        scan(i)
        assert read() == dict(pending=0, items=[])
    assert scan(2)['persistent']
    first, = read()['items']
    assert read()['pending'] == 1 and first['decision'] is None
    assert first['subject'] == '北区二号林班' and first['reviewed_scans'] == []
    assert len(first['scans']) == 3 and first['scans'][-1]['observed_at'] == first['observed_at']
    assert all(s['bt07_k'] == 370 and s['bt13_k'] == 294 and s['delta_k'] == 76 for s in first['scans'])
    assert not process_app(ws, app['id'])
    path = endpoint+'/'+first['id']
    vote = dict(version=first['version'], decision='verify')
    assert client.post(path, json=dict(vote, decision='dispatch')).status_code == 422
    assert client.post(path, json=dict(vote, latitude=0)).status_code == 422
    assert _ok(client.post(path, json=vote)) == {'ok': True}
    engine().dispose()
    assert client.post(path, json=dict(vote, decision='known')).status_code == 409
    saved, = read()['items']
    assert read()['pending'] == 0 and saved['decision'] == 'verify' and saved['reviewed_at']
    assert saved['reviewed_scans'] == saved['scans'] == first['scans']
    assert not process_app(ws, app['id'])
    scan(3, process=False)
    assert read()['items'] == [saved]
    verify_job(ws)
    next_scan, = read()['items']
    assert next_scan['id'] == first['id'] and next_scan['decision'] == 'verify'
    assert next_scan['reviewed_observed_at'] == first['observed_at'] != next_scan['observed_at']
    assert next_scan['reviewed_scans'] == first['scans']
    assert next_scan['scans'][:2] == saved['scans'][1:]
    assert client.post(path, json=dict(version=saved['version'], decision='known')).status_code == 409
    _ok(client.post(path, json=dict(version=next_scan['version'], decision='known')))
    engine().dispose()
    updated, = read()['items']
    assert updated['decision'] == 'known' and updated['reviewed_scans'] == next_scan['scans']
    with Session(engine()) as db:
        votes = list(db.scalars(select(Audit).filter_by(workspace_id=ws, object_id=first['id'],
                  action=reviews._REVIEW).order_by(Audit.created_at)))
        assert [v.data['decision'] for v in votes] == ['verify', 'known']
        assert votes[0].data['observations'][1:] == votes[1].data['observations'][:2]
    assert not process_app(ws, app['id'])
    place_fire(client, app, ws, sensor)
    assert read()['pending'] == 0


def test_review_requires_current_workspace_admin_valid_evidence_and_live_grant(client, inbox):
    app, ws, sensor, grants, body, endpoint, scan, read, _ = inbox
    for i in range(3):
        scan(i)
    item, = read()['items']
    path = endpoint+'/'+item['id']
    vote = dict(version=item['version'], decision='uncertain')
    with TestClient(application) as other:
        _, _, foreign = _operator(other, ws)
        assert other.get(endpoint).status_code == other.post(path, json=vote).status_code == 403
        other.headers['X-Workspace-ID'] = foreign
        assert other.get(endpoint).status_code == other.post(path, json=vote).status_code == 404
    assert client.post(endpoint+'/'+str(uuid4()), json=vote).status_code == 409
    _ok(client.post(path, json=vote))
    scan(3)
    with Session(engine()) as db, db.begin():
        first = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
        first.data = dict(first.data, b13_sha256='0'*64)
    # The new 2–4 triad still stands. Never carry a vote whose 1–3 evidence broke.
    reopened, = read()['items']
    assert reopened['decision'] is None and reopened['reviewed_scans'] == [] and read()['pending'] == 1
    fresh_vote = dict(vote, version=reopened['version'])
    _ok(client.put(grants, json=dict(body, version=1, bound=False)))
    assert read() == dict(pending=0, items=[])
    assert client.post(path, json=fresh_vote).status_code == 409
    _ok(client.put(grants, json=dict(body, version=2)))
    assert read()['items'] == [] and client.post(path, json=fresh_vote).status_code == 409


def test_rejected_evidence_gap_then_new_episode_and_expiry(client, inbox):
    from generic_agents.services import as_dict
    app, ws, sensor, _, _, endpoint, scan, read, clock = inbox
    for i in range(3):
        scan(i)
    first, = read()['items']
    with Session(engine()) as db:
        receipt = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
        obs = as_dict(db.get(Observation, receipt.observation_id))
    _ok(client.post('/api/observations/'+obs['id']+'/verify', json=dict(
        decision='rejected', expected_version=obs['version'], reason='首时次资料复核未通过')))
    assert read()['items'] == []
    for i in [4, 5]:
        scan(i)
        assert read()['items'] == []
    scan(6)
    latest, = read()['items']
    assert latest['id'] != first['id'] and latest['decision'] is None
    clock[0] += timedelta(minutes=21)
    assert read()['items'] == []
    assert client.post(endpoint+'/'+latest['id'], json=dict(
        version=latest['version'], decision='verify')).status_code == 409
    place_fire(client, app, ws, sensor)


def test_simultaneous_reviews_and_a_cloud_break(client, monkeypatch, inbox):
    _, ws, _, _, _, endpoint, scan, read, _ = inbox
    for i in range(3):
        scan(i)
    first, = read()['items']
    path = endpoint+'/'+first['id']

    def write(decision):
        return client.post(path, json=dict(version=first['version'], decision=decision)).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ['known', 'uncertain']))
    assert sorted(results) == [200, 409]
    engine().dispose()
    assert read()['items'][0]['decision'] == ('known' if results[0] == 200 else 'uncertain')
    sample = worker.thermal_sample
    with monkeypatch.context() as patch:
        patch.setattr(worker, 'thermal_sample', lambda *args: replace(sample(*args), cloud_masked=True))
        assert scan(3)['quality'] == 'possibly_obscured'
    for i in [4, 5]:
        assert read()['items'] == []
        scan(i)
    assert read()['items'] == []
    scan(6)
    next_run, = read()['items']
    assert next_run['id'] != first['id'] and next_run['decision'] is None
    assert write('verify') == 409
    with Session(engine()) as db:
        assert len(list(db.scalars(select(Audit).filter_by(workspace_id=ws, action=reviews._REVIEW)))) == 1


def _early_inbox(client, endpoint):
    reply = client.get(endpoint, params={'include_recent': 'true'})
    assert 'no-store' in reply.headers['cache-control']
    return _ok(reply)


def test_gap_in_b13_restarts_counter_without_dropping_hot_scan(client, monkeypatch, inbox):
    _, _, _, _, _, endpoint, scan, read, _ = inbox
    original = worker.thermal_sample
    offsets = iter((-59,59,59,59))
    def shifted(*args):
        raw = original(*args)
        return replace(raw,observed13_at=raw.observed_at+timedelta(seconds=next(offsets)))
    monkeypatch.setattr(worker,'thermal_sample',shifted)
    for i,n in enumerate((1,1,2,3)):
        row = scan(i)
        assert row['anomaly'] is True and row['consecutive']==n and row['persistent']==(n==3)
        engine().dispose()
        live = _early_inbox(client,endpoint)
        assert live['pending']==int(n==3)
        current, = live['items' if n==3 else 'recent']
        assert len(current['scans'])==n and current['observed_at']==row['observed_at']
    assert read()['pending']==1


def test_signed_legacy_three_scan_claim_rechecked_without_rewriting_data(client, monkeypatch, inbox):
    from generic_agents import fire_thermal,industry_himawari
    from tests.test_fire_himawari import status
    _, ws, _, grants, _, endpoint, scan, read, clock = inbox
    original = worker.thermal_sample
    offsets = iter((-59,59,59))
    def shifted(*args):
        raw = original(*args)
        return replace(raw,observed13_at=raw.observed_at+timedelta(seconds=next(offsets)))
    monkeypatch.setattr(industry_himawari,'now',lambda:clock[0])
    # Issue authentic receipts under the earlier, shortwave-only continuity rule.
    with monkeypatch.context() as legacy:
        legacy.setattr(worker,'thermal_sample',shifted)
        legacy.setattr(fire_thermal,'consecutive_pair',lambda a,b,c,d: (c-a)==timedelta(minutes=10))
        for i in range(3):
            assert scan(i)['consecutive']==i+1
        assert read()['pending']==1
        assert '连续' in status(client,grants)['summary']
    def snapshot():
        with Session(engine()) as db:
            receipts = db.scalars(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
            return [(r.id,r.data,db.get(Observation,r.observation_id).data) for r in receipts]
    before = snapshot()
    engine().dispose()
    assert _early_inbox(client,endpoint)==dict(pending=0,items=[],recent=[])
    assert '待复测' in status(client,grants)['summary']
    assert len(before)==3 and before==snapshot()


def test_recent_tracks_each_processed_scan_without_accepting_early_votes(client, inbox):
    app, ws, _, _, _, endpoint, scan, read, _ = inbox
    empty = dict(pending=0, items=[])
    assert read() == empty
    assert _early_inbox(client, endpoint) == dict(empty, recent=[])
    scans, early_ids = [], []
    for i in range(2):
        assert scan(i)['consecutive'] == i+1
        assert read() == empty
        assert _ok(client.get(endpoint+'?include_recent=false')) == empty
        with Session(engine()) as db:
            last = db.scalar(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot.desc()))
            obs = db.get(Observation, last.observation_id)
            early_ids.append(obs.id)
            scans.append(dict(observed_at=reviews._utc(obs.observed_at), bt07_k=370,
                              bt13_k=294, delta_k=76))
            expected = dict(id=obs.id, subject='北区二号林班', scans=list(scans),
                            received_at=reviews._utc(obs.created_at), observed_at=scans[-1]['observed_at'],
                            # Native H09 pixel centre and enclosing radius at the configured site.
                            latitude=24.513271, longitude=117.647332, uncertainty_m=1867)
        # No review version, decision, receipt IDs or raw device payloads in the preview.
        assert _early_inbox(client, endpoint) == dict(empty, recent=[expected])
        for early_id in early_ids:
            assert client.post(endpoint+'/'+early_id, json=dict(version=0, decision='verify')).status_code == 409
        engine().dispose()
        assert _early_inbox(client, endpoint) == dict(empty, recent=[expected])
        assert not process_app(ws, app['id'])
    assert len(set(early_ids)) == 2
    assert scan(2)['persistent']
    inbox_now = read()
    assert inbox_now['pending'] == 1
    item, = inbox_now['items']
    assert item['id'] not in early_ids and item['scans'][:2] == scans and item['decision'] is None
    assert _early_inbox(client, endpoint) == dict(inbox_now, recent=[])
    for early_id in early_ids:
        assert client.post(endpoint+'/'+early_id, json=dict(version=0, decision='known')).status_code == 409
    with Session(engine()) as db:
        assert db.scalar(select(Audit.id).filter_by(workspace_id=ws, action=reviews._REVIEW)) is None


def test_recent_requires_admin_current_workspace_and_current_grant(client, inbox):
    _, ws, _, grants, body, endpoint, scan, _, _ = inbox
    scan(0)
    preview, = _early_inbox(client, endpoint)['recent']
    with TestClient(application) as other:
        _, _, foreign = _operator(other, ws)
        assert other.get(endpoint+'?include_recent=true').status_code == 403
        other.headers['X-Workspace-ID'] = foreign
        assert other.get(endpoint+'?include_recent=true').status_code == 404
    for revision, bound in [(1, False), (2, True)]:
        _ok(client.put(grants, json=dict(body, version=revision, bound=bound)))
        assert _early_inbox(client, endpoint) == dict(items=[], pending=0, recent=[])
        assert client.post(endpoint+'/'+preview['id'], json=dict(version=0, decision='verify')).status_code == 409


@pytest.mark.parametrize('failure', ['expired', 'failed', 'current_proof', 'previous_proof'])
def test_recent_never_falls_back_to_an_older_or_shortened_chain(client, inbox, failure):
    _, ws, _, _, _, endpoint, scan, _, clock = inbox
    scan(0)
    scan(1)
    preview, = _early_inbox(client, endpoint)['recent']
    assert len(preview['scans']) == 2
    if failure == 'expired':
        clock[0] += timedelta(minutes=21)
    else:
        with Session(engine()) as db, db.begin():
            first, last = db.scalars(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
            if failure == 'failed':
                db.get(Observation, last.observation_id).status = 'failed'
            else:
                receipt = first if failure == 'previous_proof' else last
                receipt.data = dict(receipt.data, b07_sha256='0'*64)
    assert _early_inbox(client, endpoint) == dict(items=[], pending=0, recent=[])


def test_recent_clears_on_missing_band_cloud_and_unprocessed_scan(client, monkeypatch, inbox):
    _, ws, _, _, _, endpoint, scan, _, _ = inbox
    empty = dict(items=[], pending=0, recent=[])
    scan(0)
    assert len(_early_inbox(client, endpoint)['recent']) == 1

    def missing(slot, segment, band):
        if band == 13:
            raise worker.NotAvailable()
        return b'7'

    with monkeypatch.context() as patch:
        patch.setattr(worker, 'fetch', missing)
        scan(1, process=False)
    assert _early_inbox(client, endpoint) == empty
    assert scan(2)['consecutive'] == 1
    preview, = _early_inbox(client, endpoint)['recent']
    assert len(preview['scans']) == 1
    scan(3, process=False)
    assert _early_inbox(client, endpoint) == empty
    assert verify_job(ws)['consecutive'] == 2
    assert len(_early_inbox(client, endpoint)['recent'][0]['scans']) == 2
    sample = worker.thermal_sample
    with monkeypatch.context() as patch:
        patch.setattr(worker, 'thermal_sample', lambda *args: replace(sample(*args), cloud_masked=True))
        assert scan(4)['quality'] == 'possibly_obscured'
    assert _early_inbox(client, endpoint) == empty
    assert scan(5)['consecutive'] == 1
    assert len(_early_inbox(client, endpoint)['recent'][0]['scans']) == 1


@pytest.mark.parametrize("change", ["valid", "first", "last", "expired", "failed", "revoke"])
def test_interrupted_is_read_only_tied_to_both_slots_and_temporary(client, monkeypatch, inbox, change):
    _, ws, _, grants, body, endpoint, scan, read, clock = inbox
    scan(0)
    scan(1)
    previous, = _early_inbox(client, endpoint)["recent"]
    sample = worker.thermal_sample
    with monkeypatch.context() as patch:
        patch.setattr(worker, "thermal_sample", lambda *args: replace(sample(*args), cloud_masked=True))
        assert scan(2)["quality"] == "possibly_obscured"
    path = endpoint + "?include_recent=true&include_interrupted=true"
    assert _early_inbox(client, endpoint) == dict(pending=0, items=[], recent=[])
    row, = _ok(client.get(path))["interrupted"]
    at = row["interrupted_at"]
    assert row == dict(previous, interrupted_at=at, reason="可能有云层遮挡")
    assert at > previous["observed_at"]
    assert client.post(endpoint+"/"+row["id"], json=dict(decision="verify", version=0)).status_code == 409
    assert read() == dict(pending=0, items=[])
    if change == "valid":
        engine().dispose()
        assert _ok(client.get(path))["interrupted"] == [row]
        assert scan(3)["consecutive"] == 1
        assert len(_early_inbox(client, endpoint)["recent"]) == 1
    elif change == "expired":
        clock[0] += timedelta(minutes=10, seconds=1)
    elif change == "revoke":
        _ok(client.put(grants, json={**body, "version":1, "bound":False}))
    else:
        with Session(engine()) as db, db.begin():
            first, _, last = db.scalars(select(Receipt).filter_by(workspace_id=ws).order_by(Receipt.slot))
            if change == "failed":
                db.get(Observation, last.observation_id).status = "failed"
            else:
                target = first if change == "first" else last
                target.data = dict(target.data, b13_sha256='0'*64)
    assert _ok(client.get(path))["interrupted"] == []
