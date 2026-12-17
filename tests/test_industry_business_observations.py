"""A device covers a place. Its observations only belong to designated workflows."""
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_observation import (
    IndustryObservationGrant, list_smoke_signals, read_observations,
)
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _operator
from tests.test_setup_trial import _ok


def test_same_parcel_does_not_turn_smoke_into_fourteen_other_kinds_of_evidence(client, account):
    with TestClient(app) as staff:
        release = _publish(client, _operator(staff, account[2])[0])
    principal, url, binding, subject = _sources(client, release)
    keys = {b['sheet']['code']:b['key'] for b in release['businesses']}
    assert len(keys) == 15
    operations = URL+'/'+release['id']+'/operations'
    choices = _ok(client.get(url))
    assert [b['key'] for b in choices['businesses'] if b['smoke']] == [keys['smoke']]

    def check(expected, observation=None):
        engine().dispose()
        with Session(engine()) as db:
            records = {}
            for code, key in keys.items():
                row = SimpleNamespace(**{**vars(subject), 'business_key':key})
                items = read_observations(db, principal, release, row)
                if items:
                    records[code] = [item['signal_id'] for item in items]
            assert records == {code: [observation] for code in expected}
            assert bool(list_smoke_signals(db, principal, release)) == ('smoke' in expected)

    _ok(client.put(url, json=binding))
    signal = _ingest(client, binding, {'smoke_concentration': 90})
    check(['smoke'], signal)
    assert _ok(client.get(operations))['feeds'][0]['businesses'] == ['火情识别与二次核验']

    change = dict(binding, version=1, metric='anomaly', threshold=None, release_id=release['release_id'])
    for bad in (None, [], [keys['smoke']], [keys['risk']]*2, ['other']):
        assert client.put(url, json=dict(change, business_keys=bad)).status_code == 422
    selected = [keys['patrol'], keys['wildlife']]
    body = dict(change, business_keys=selected)
    assert client.put(url, json=dict(body, release_id=str(uuid4()))).status_code == 409
    assert client.put(url, json=dict(body, metric='smoke_detected')).status_code == 422
    assert _ok(client.put(url, json=body))['business_keys'] == selected
    assert client.put(url, json=body).status_code == 409
    check([])  # The old result cannot be reinterpreted as a new signal.
    acquired = _ingest(client, binding, {'anomaly': True, 'smoke_concentration': 91}, mode='manual')
    check(['patrol','wildlife'], acquired)
    saved, = _ok(client.get(url))['grants']
    assert saved['version'] == 2 and saved['business_keys'] == selected
    body.update(version=2, business_keys=[keys['patrol']])
    _ok(client.put(url,json=body))
    check([])
    check(['patrol'], _ingest(client, binding, {'anomaly': True}))

    # Legacy grants with multiple possible consumers must be scoped before reuse.
    with Session(engine()) as db, db.begin():
        grant = db.query(IndustryObservationGrant).filter_by(app_id=release['id']).one()
        grant.data = {k:v for k,v in grant.data.items() if k != 'business_keys'}
    check([])
    assert _ok(client.get(operations))['feeds'][0]['state'] == 'unassigned'
    _ok(client.put(url, json=dict(body, version=3, bound=False)))
    assert not _ok(client.get(operations))['feeds']


def test_only_identical_rule_can_restore_an_existing_alert(client):
    from generic_agents.industry_task_models import IndustryTask
    from generic_agents.industry_worker import process_app
    from tests.test_industry_automation import smoke_app

    release = smoke_app(client)
    p, url, body, _ = _sources(client, release)
    legacy = dict(body, metric='anomaly', threshold=None)
    assert client.put(url, json=dict(legacy, release_id=release['release_id'])).status_code == 422
    assert not _ok(client.put(url, json=legacy))['available']
    assert not _ok(client.get(url))['grants'][0]['available']
    _ok(client.put(url, json=dict(body, version=1)))
    original = _ingest(client, body, {'smoke_concentration': 75})
    assert process_app(p.workspace_id, release['id'])
    item, = _ok(client.get(URL+'/'+release['id']+'/tasks'))['items']

    def evidence():
        with Session(engine()) as db:
            row = db.get(IndustryTask, item['id'])
            return [reading['signal_id'] for reading in read_observations(db, p, release, row)]

    assert evidence() == [original]
    _ok(client.put(url, json=dict(body, version=2, bound=False)))
    assert not evidence()
    _ok(client.put(url, json=dict(body, version=3)))
    assert evidence() == [original]
    _ok(client.put(url, json=dict(body, version=4, threshold=90)))
    assert not evidence()
    _ok(client.put(url, json=dict(body, version=5)))
    assert not evidence()
    fresh = _ingest(client, body, {'smoke_concentration': 80})
    assert evidence() == [fresh]
