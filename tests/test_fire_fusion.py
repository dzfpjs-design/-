"""Check that context enriches smoke investigations without creating or clearing alarms."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from generic_agents.db import engine
from generic_agents.fire_fusion import combine, project, relate
from generic_agents.industry_worker import process_app
from generic_agents.models import now
from tests.test_industry_automation import smoke_app
from tests import test_industry_fire as integrated
from tests.test_industry_camera_views import NORTH, place
from tests.test_industry_observation import _ingest, _sources
from tests.test_industry_preview import URL
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish

watch = integrated.watch


def _hotspot(stamp):
    return dict(observed_at=stamp.isoformat(), quality='usable', latitude=NORTH['lat'],
                longitude=NORTH['lon'], uncertainty_m=2500, anomaly=True, persistent=True,
                consecutive=3)


def _read(metric, attributes, survey, incident, point=NORTH):
    context = project(metric, attributes, survey)
    assert context
    item = dict(observed_at=survey.isoformat(), context=context)
    relate(item, point, SimpleNamespace(created_at=incident))
    return item


@pytest.mark.parametrize('change', [
    {'observed_at': '2026-10-05T11:50:00'}, {'observed_at': '2016-05-01T00:00:00Z'},
    {'uncertainty_m': 0}, {'uncertainty_m': 10001}, {'latitude': float('nan')},
    {'longitude': 200}, {'latitude': True}, {'consecutive': True}, {'consecutive': 2},
    {'anomaly': False}, {'persistent': 1}, {'quality': 'unverified'},
])
def test_reject_invalid_and_retimed_satellite_readings(change):
    stamp = now()
    assert project('thermal_anomaly', {**_hotspot(stamp), **change}, stamp) is None


@pytest.mark.parametrize('change', [
    {'wind_m_s': -1}, {'wind_m_s': True}, {'wind_m_s': float('inf')},
    {'humidity_pct': 101}, {'humidity_pct': '20'}, {'rain_mm': -2},
])
def test_reject_invalid_weather_readings(change):
    values = {'wind_m_s': 5, 'humidity_pct': 20, **change}
    assert project('fire_weather', values, now()) is None


@pytest.mark.parametrize('quality', ['missing', 'possibly_obscured', 'insufficient_background',
                                    'fixed_source', 'twilight', 'suspect'])
def test_masked_pixels_are_observation_gaps_even_if_alarm_flag_supplied(quality):
    stamp = now()
    attrs = dict(_hotspot(stamp), quality=quality, note='private')
    item = _read('thermal_anomaly', attrs, stamp, stamp)
    assert item['context']['kind'] == 'gap'
    assert '补充观测' in item['summary'] and 'private' not in str(item)
    assert not item.get('context_alert')
    result = combine([item], [], None, has_location=True)
    assert not result['sources'] and '不足以排除' in result['title']


def test_single_pixel_can_require_review_but_is_not_independent_corroboration():
    stamp = now()
    attrs = dict(_hotspot(stamp), consecutive=1, persistent=False)
    item = _read('thermal_anomaly', attrs, stamp, stamp)
    field = [{'findings': {'field': 'clear'}}]
    result = combine([item], field, None, has_location=True)
    assert item['context_alert'] and not result['sources'] and result['conflict']
    for delta in (-901, 901):
        late = stamp + timedelta(seconds=delta)
        distant = _read('thermal_anomaly', attrs, stamp, late)
        weather = _read('fire_weather', dict(wind_m_s=10, humidity_pct=25), stamp, late)
        assert not distant.get('context_alert') and not weather.get('exposure')
        assert not combine([distant, weather], field, None, has_location=True)['conflict']


def test_fusion_counts_aligned_modalities_once_and_keeps_unaligned_reports_for_review():
    stamp = now()
    thermal = _read('thermal_anomaly', _hotspot(stamp), stamp, stamp)
    camera = dict(verdict='alarm', source='camera', coverage='inside')
    sensor = dict(verdict='alarm', source='sensor')
    flight = dict(verdict='alarm', aligned=True)
    readings = [thermal, sensor, camera, camera]
    result = combine(readings, [], flight, has_location=True)
    assert result['sources'] == sorted(['摄像头', '烟雾传感器', '卫星热异常', '无人机'])
    uncertain = dict(camera, coverage='outside')
    result = combine([uncertain], [{'findings': {'field': 'clear'}}],
                     dict(flight, aligned=False), has_location=True)
    assert result['conflict'] and not result['sources']
    assert any('航线' in detail for detail in result['reasons'])


def _context_grant(client, sensor, name, kind, metric, field):
    source = publish(client, manifest('source', name=name, allowed_agent_roles=['perception'],
        description='卫星和气象观测', execution={'adapter': 'upload'},
        specification={'source_type': kind, 'timezone': 'UTC'}))
    extractor = publish(client, manifest('specialist_model', name=name + '_extractor',
        description='观测值提取', allowed_agent_roles=['perception'],
        execution={'adapter': 'builtin', 'handler': 'numeric_rules'},
        specification={'rules': [{'id': 'context', 'field': field, 'operator': 'gt', 'threshold': 1}]}))
    return dict(sensor, source_id=source['id'], extractor_id=extractor['id'], source=kind,
                metric=metric, threshold=None, max_age_seconds=3600)


def test_context_grants_accompany_only_alarms_in_time_and_space_then_revoke(client):
    app = smoke_app(client)
    principal, grants, sensor, _ = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    weather = _context_grant(client, sensor, 'weather', 'sensor', 'fire_weather', 'wind_m_s')
    for binding in (sensor, sat, weather):
        _ok(client.put(grants, json=binding))

    def tick():
        return process_app(principal.workspace_id, app['id'])

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    assert client.put(grants, json=dict(sensor, metric='thermal_anomaly', threshold=None)).status_code == 422
    assert client.put(grants, json=dict(sat, metric='fire_weather')).status_code == 422
    _ingest(client, weather, dict(wind_m_s=9, humidity_pct=30, rain_mm=0))
    _ingest(client, sat, _hotspot(now() - timedelta(seconds=1020)), age=1020)
    _ingest(client, sat, _hotspot(now() - timedelta(seconds=1)))
    assert not tick()
    assert _ok(client.get(queue))['items'] == []

    _ingest(client, sensor, dict(smoke_concentration=88))
    assert tick()
    row, = _ok(client.get(queue))['items']
    assert row['urgent']
    path = queue + '/' + row['id']
    first = evidence()
    assert first['fusion']['sources'] == ['烟雾传感器']
    assert any('低湿' in text for text in first['fusion']['reasons'])
    assert len(first['items']) == 3  # the older satellite sample is outside the incident
    assert any('待确认现场位置' in item['summary'] for item in first['items'])
    assert not tick()
    engine().dispose()
    place(client, path)
    joined = evidence()
    assert joined['fusion']['sources'] == sorted(['烟雾传感器', '卫星热异常'])
    assert any('足迹半径' in item['summary'] for item in joined['items'])
    assert {item.get('use') for item in joined['items']} == {None,'气象参考','热源线索'}
    assert joined['token'] != first['token']
    assert sum(item['triggered'] for item in joined['items']) == 1
    assert all(item['verdict'] == 'unknown' for item in joined['items'] if not item['triggered'])
    assert len(_ok(client.get(queue))['items']) == 1

    place(client, path, revision=1, lat=NORTH['lat'] + .1)
    outside = evidence()
    assert outside['fusion']['sources'] == ['烟雾传感器']
    assert any('未覆盖' in item['summary'] for item in outside['items'])
    place(client, path, revision=2)
    restored = evidence()
    assert restored['fusion']['sources'] == joined['fusion']['sources']

    for binding in (sat, weather):
        _ok(client.put(grants, json=dict(binding, version=1, bound=False)))
    engine().dispose()
    revoked = evidence()
    assert revoked['token'] != restored['token'] and len(revoked['items']) == 1
    assert revoked['fusion']['sources'] == ['烟雾传感器'] and not revoked['fusion']['reasons']
    for binding in (sat, weather):
        _ok(client.put(grants, json=dict(binding, version=2)))
    assert len(evidence()['items']) == 1


def _age_case(path, minutes=35):
    """Shift only the test intake clock. Access, processing and source freshness remain live."""
    from sqlalchemy.orm import Session
    from generic_agents.industry_task_models import IndustryTask
    with Session(engine()) as db, db.begin():
        db.get(IndustryTask, path.rsplit('/', 1)[1]).created_at = now() - timedelta(minutes=minutes)


def test_followup_hotspot_outside_the_intake_window_is_a_new_lead(client):
    app = smoke_app(client)
    p, grants, sensor, _ = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    for binding in (sensor, sat):
        _ok(client.put(grants, json=binding))
    _ingest(client, sensor, dict(smoke_concentration=88))
    assert process_app(p.workspace_id, app['id'])
    item, = _ok(client.get(queue))['items']
    path = queue+'/'+item['id']
    _age_case(path)

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    _ingest(client, sat, _hotspot(now()-timedelta(seconds=1)))
    assert len(evidence()['items']) == 1
    place(client, path)
    engine().dispose()
    active = evidence()
    after, = [r for r in active['items'] if r['source'] == '卫星热红外']
    assert '核查期间' in after['summary'] and '连续 3 次热异常' in after['summary']
    assert after['use'] == '热源线索' and not after['triggered']
    assert active['fusion']['sources'] == ['烟雾传感器']
    assert any('核查期间卫星发现热异常' in t for t in active['fusion']['reasons'])
    process_app(p.workspace_id, app['id'])  # the original intake may need acknowledgement
    assert len(_ok(client.get(queue))['items']) == 1
    place(client, path, revision=1, lat=NORTH['lat']+.1)
    assert len(evidence()['items']) == 1
    place(client, path, revision=2)
    assert len(evidence()['items']) == 2
    _ok(client.put(grants, json=dict(sat, version=1, bound=False)))
    engine().dispose()
    assert len(evidence()['items']) == 1
    _ok(client.put(grants, json=dict(sat, version=2)))
    assert len(evidence()['items']) == 1


def test_followup_heat_blocks_old_exclusion_and_cannot_rewrite_a_closed_file(client, watch):
    from tests.test_industry_tasks import _command

    path, sign, submit, tick = watch
    grants = path.rsplit('/tasks/', 1)[0]+'/observation-grants'
    sensor, = _ok(client.get(grants))['grants']
    seed = dict(entity_id=sensor['entity_id'], bound=True, version=0)
    sat = _context_grant(client, seed, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    _ok(client.put(grants, json=sat))
    place(client, path)
    _age_case(path)
    submit('现场尚无法判断', findings={'field': 'unknown'})
    assert tick() and tick()
    submit('复核北坡', fire_action='recheck')
    submit('现场复核未见烟', findings={'field': 'clear'})
    actor, ready = sign()
    before = ready['incident_evidence']
    assert 'exclude' in before['fire']['choices']
    stale = _command(ready, 'advance', note='未见异常，核对后排除', fire_action='exclude',
                     evidence_token=before['token'])
    _ingest(client, sat, _hotspot(now()), age=0)
    engine().dispose()
    assert actor.post(path, json=stale).status_code == 409
    actor, updated = sign()
    after = updated['incident_evidence']
    assert after['token'] != before['token'] and after['fusion']['conflict']
    assert 'exclude' not in after['fire']['choices'] and 'recheck' in after['fire']['choices']
    invalid = _command(updated, 'advance', note='直接排除', fire_action='exclude', evidence_token=after['token'])
    assert actor.post(path, json=invalid).status_code == 409
    submit('核对卫星发现的新热源', fire_action='recheck')
    submit('已核对热点位置，现场排除火情', findings={'field': 'clear'})
    submit('已核对原报警与卫星热源，确认排除', fire_action='exclude')
    closed = _ok(client.get(path))
    assert closed['status'] == 'completed'
    evidence = closed['incident_evidence']
    assert not evidence['changed'] and any('核查期间' in it['summary'] for it in evidence['items'])
    _ingest(client, sat, _hotspot(now()), age=0)
    engine().dispose()
    archived = _ok(client.get(path))['incident_evidence']
    assert archived['token'] == evidence['token'] and archived['items'] == evidence['items']


def test_himawari_followup_rechecks_its_original_three_scans_after_correction(client, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.models import Observation
    from tests import test_fire_himawari as h09

    h09.freeze_scans(monkeypatch)
    slot = h09.worker._latest(now())
    app, ws, sensor, _, _ = h09.setup_watch(client)
    path = h09.place_fire(client, app, ws, sensor)
    _age_case(path, 60)
    h09.simulate(monkeypatch)
    monkeypatch.setattr(h09.worker, 'now', lambda: at)
    for index in (2, 1, 0):
        at = slot + timedelta(minutes=13 - index*10)
        h09.due(ws)
        assert h09.worker.watch_once(ws)
        assert h09.verify_job(ws)['consecutive'] == 3-index

    def evidence():
        engine().dispose()
        return _ok(client.get(path))['incident_evidence']

    before = evidence()
    assert any('核查期间连续 3 次热异常' in it['summary'] and it.get('satellite_received_at')
               for it in before['items'])
    assert before['fusion']['sources'] == ['烟雾传感器']
    with Session(engine()) as db:
        receipts = db.scalars(select(h09.Receipt).filter_by(workspace_id=ws).order_by(h09.Receipt.slot)).all()
        observations = [db.get(Observation, r.observation_id) for r in receipts]
    for i, obs in enumerate(observations):
        _ok(client.post('/api/observations/'+obs.id+'/verify', json=dict(
            decision='rejected', expected_version=obs.version, reason='热异常复核未通过')))
        if not i:
            changed = evidence()
            assert changed['token'] != before['token']
            assert not any('连续 3 次' in it['summary'] for it in changed['items'])
            assert any('热异常待复测' in it['summary'] for it in changed['items'])
    assert len(evidence()['items']) == 1


def test_followup_rejects_ambiguous_sites_and_unrelated_or_stale_readings(client):
    app = smoke_app(client)
    p, grants, sensor, _ = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    sat['max_age_seconds'] = 600
    weather = _context_grant(client, sensor, 'weather', 'sensor', 'fire_weather', 'wind_m_s')
    for binding in (sensor, sat, weather):
        _ok(client.put(grants, json=binding))

    def alert(value):
        _ingest(client, sensor, dict(smoke_concentration=value))
        assert process_app(p.workspace_id, app['id'])
        return _ok(client.get(queue))['items']

    first, = alert(88)
    path = queue+'/'+first['id']
    place(client, path)
    _age_case(path)
    _ingest(client, sat, _hotspot(now()-timedelta(seconds=660)), age=660)
    _ingest(client, sat, dict(_hotspot(now()-timedelta(seconds=1)), quality='possibly_obscured'))
    _ingest(client, sat, dict(_hotspot(now()-timedelta(seconds=1)),
                             persistent=False, consecutive=0, anomaly=False))
    _ingest(client, weather, dict(wind_m_s=11, humidity_pct=20))
    _ingest(client, sensor, dict(smoke_concentration=4))
    assert len(_ok(client.get(path))['incident_evidence']['items']) == 1
    cases = alert(91)
    assert len(cases) == 2
    other, = [case for case in cases if case['id'] != first['id']]
    second = queue+'/'+other['id']
    place(client, second)
    _age_case(second, 20)
    _ingest(client, sat, _hotspot(now()-timedelta(seconds=1)))
    for case in (path, second):
        evidence = _ok(client.get(case))['incident_evidence']
        assert not any(it['source'] == '卫星热红外' for it in evidence['items'])
