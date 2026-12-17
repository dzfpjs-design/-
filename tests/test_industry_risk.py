from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.industry_risk_plan import CHINA, Plan, forecast
from generic_agents.models import now
from tests.test_forest_agent_journeys import _publish
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _operator
from tests.test_setup_trial import _ok


def _plan():
    clock = now().astimezone(CHINA)
    def at(minutes):
        return (clock + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M')
    return dict(source='县气象台', issued=at(-60), origin='站', dwell=10,
                zones=[dict(name='北坡', vegetation='yes'), dict(name='南坡'), dict(name='林场')],
                windows=[dict(start=at(60), end=at(82), forecasts=[dict(humidity=15, wind=12), dict(warning='yes'), {}]),
                         dict(start=at(82), end=at(142), forecasts=[{}, {}, {}])],
                roads=[dict(a='站', b='南坡', blocked=True), dict(a='站', b='北坡', minutes=1),
                       dict(a='站', b='桥', minutes=3), dict(a='桥', b='南坡', minutes=3)])


def test_route_by_time_and_warning():
    first, second = forecast(Plan(**_plan()), now())
    assert first['path'] == ['站', '桥', '南坡', '桥', '站'] and first['minutes'] == 22
    assert first['places'][1]['omitted'] == '时段内无法兼顾'
    assert first['places'][2]['omitted'] == '无可通道路'
    assert second['minutes'] == 34
    assert all(place['level'] == '资料待补' for place in second['places'])
    plan = _plan()
    plan['windows'].reverse()
    with pytest.raises(HTTPException, match='重叠'):
        forecast(Plan(**plan), now())


def test_saved_plan_creates_one_real_patrol(client, account):
    with TestClient(app) as staff:
        operator, _, _ = _operator(staff, account[2])
        release = _publish(client, operator)
        path = URL + '/' + release['id']
        url = path + '/risk'
        state = _ok(client.get(url))
        assert state['can_edit'] and state['recipient']
        body = dict(release_id=state['release_id'], request_id=str(uuid4()), previous=None,
                    plan=_plan(), prepare=False)
        assert staff.post(url, json=body).status_code == 403
        draft = _ok(client.post(url, json=body))
        assert _ok(client.post(url, json=body)) == draft
        assert _ok(client.get(url))['current']['results'] == []
        body.update(previous=draft['id'], prepare=True, request_id=str(uuid4()))
        prepared = _ok(client.post(url, json=body))
        assert client.post(url, json={**body, 'request_id': str(uuid4())}).status_code == 409
        engine().dispose()
        assert _ok(client.get(url))['current']['results'][0]['stops'] == ['南坡']
        confirm = dict(request_id=str(uuid4()), previous=prepared['id'], release_id=state['release_id'],
                       recipient=state['recipient'], accept=True, index=0)
        issue = url + '/confirm'
        assert client.post(issue, json={**confirm, 'accept': False}).status_code == 409
        assert staff.post(issue, json=confirm).status_code == 403
        dispatched = _ok(client.post(issue, json=confirm))
        engine().dispose()
        assert _ok(client.post(issue, json=confirm)) == dispatched
        assert client.post(issue, json={**confirm, 'request_id': str(uuid4())}).status_code == 409
        assert len(_ok(client.get(url))['history']) == 1
        task = _ok(client.get(path + '/tasks/' + dispatched['task_id']))
        assert task['status'] == 'pending' and task['urgent']
        assert '站 → 桥 → 南坡 → 桥 → 站' in task['description']
        from tests.test_industry_tasks import _post
        _post(client, path + '/tasks/' + dispatched['task_id'], task, 'accept')
        accepted = _ok(client.get(path + '/tasks/' + dispatched['task_id']))
        assert '站 → 桥 → 南坡 → 桥 → 站' in accepted['answers']['route']
        assert _ok(client.get(url))['history'][0]['state'] == '办理中'
        from tests.test_industry_observation import _sources, _ingest
        _, grants, binding, parcel = _sources(client, release)
        key = next(b['key'] for b in release['businesses'] if b['sheet']['code'] == 'risk')
        binding.update(metric='anomaly', threshold=None, release_id=state['release_id'], business_keys=[key])
        saved = _ok(client.put(grants, json=binding))
        _ingest(client, binding, {'anomaly': True, 'smoke_concentration': 85})
        assert _ok(client.get(url))['subjects'] == [parcel.subject]
        plan = _plan()
        plan['zones'][2]['name'] = parcel.subject
        body.update(previous=prepared['id'], request_id=str(uuid4()), plan=plan)
        _ok(client.post(url, json=body))
        result = _ok(client.get(url))['current']['results'][0]
        zone = next(z for z in result['places'] if z['name'] == parcel.subject)
        assert '监测异常待核对' in zone['reasons']
        _ok(client.put(grants, json={**binding, 'bound': False, 'version': saved['version']}))
        assert _ok(client.get(url))['stale']
