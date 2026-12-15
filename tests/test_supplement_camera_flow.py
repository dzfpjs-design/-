"""Camera recovery through the local HTTP supplier and the production selection engine."""
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.models import Acquisition, now
from tests.test_sensing_selection import asset, current, dispatch, monitor, observe, scan, supplier
from tests.test_vertical_slice import entity, manifest, publish


def _cameras(client, supplier):
    site_schema = {'type':'object','required':['name', 'temperature'], 'additionalProperties':False,
                   'properties':{'name':{'type':'string'}, 'temperature':{'type':'number'},
                                 'smoke_probability':{'type':'number'}}}
    package = publish(client, manifest(specification={'entity_schemas':{'site':site_schema}}))
    plot = entity(client, package)
    fields = ['smoke_probability']
    contract = dict(fields=fields, modalities=['image'], actions=['capture_image'])
    source = publish(client, manifest('source', name='camera_evidence', allowed_agent_roles=['perception'],
        execution={'adapter':'http', 'endpoint':supplier['url'] + '/observe',
                   'receipt_endpoint':supplier['url'] + '/receipt', 'side_effect':True},
        specification={'timezone':'UTC','observation_capability':contract}))
    offline = asset(client, plot, source, **contract, health='offline', latency_seconds=1)
    expired = asset(client, plot, source, **contract, latency_seconds=2,
                    health_observed_at=(now()-timedelta(minutes=30)).isoformat(),
                    health_valid_until=(now()-timedelta(minutes=1)).isoformat())
    first = asset(client, plot, source, **contract, latency_seconds=8)
    alternate = asset(client, plot, source, **contract, latency_seconds=14)
    policy = monitor(client, plot, source, [offline, expired, alternate, first], fields=fields,
                     allowed_modalities=['image'], allowed_actions=['capture_image'], max_attempts=2)
    return plot, source, first, alternate, policy


@pytest.mark.parametrize('mode', ['rejected', 'unknown'])
def test_camera_recovery_waits_for_a_definitive_receipt(client, supplier, mode):
    plot, source, first, alternate, policy = _cameras(client, supplier)
    supplier['modes'][first['external_id']] = mode
    request, = scan(client, policy)
    assert scan(client, policy) == []
    plan = current(client)
    available = [c['asset_id'] for c in plan['data']['candidates'] if c['eligible']]
    assert available == [first['id'], alternate['id']]
    dispatch(policy, request)
    engine().dispose()
    dispatch(policy, request)
    assert len(supplier['calls']) == 1
    call, = supplier['calls']
    assert call['asset_external_id'] == first['external_id'] and call['action'] == 'capture_image'
    next_plan = current(client)
    assert plan['id'] == next_plan['id']
    if mode == 'unknown':
        assert next_plan['data']['escalation_code'] == 'unknown_action'
        assert scan(client, policy) == [] and len(supplier['calls']) == 1
        return
    retry = next_plan['data']['current_acquisition_id']
    assert retry != request
    with Session(engine()) as db:
        assert db.get(Acquisition,retry).data['sensor_asset_id'] == alternate['id']
    dispatch(policy,retry)
    assert [c['asset_external_id'] for c in supplier['calls']] == [first['external_id'], alternate['external_id']]
    assert current(client)['status'] == 'awaiting_observation'
    observation = observe(client, policy, plot, source, retry, {'smoke_probability':0.65})
    final = current(client)
    assert final['status'] == 'completed'
    assert observation['id'] in {item['observation_id'] for item in final['data']['result']['observation_evidence']}
    assert scan(client, policy) == [] and len(supplier['calls']) == 2
