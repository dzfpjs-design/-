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


@pytest.mark.parametrize('flags', [{'cloud_masked': True}, {'water_masked': True},
                                   {'cloud_masked': 0}, {'water_masked': 'false'},
                                   {'water_masked': None}])
@pytest.mark.parametrize('hot', [True, False])
def test_explicit_mask_or_invalid_flag_prevents_both_heat_and_clear(flags, hot):
    stamp = now()
    attrs = dict(_hotspot(stamp), **flags)
    if not hot:
        attrs.update(anomaly=False, persistent=False, consecutive=0)
    item = _read('thermal_anomaly', attrs, stamp, stamp)
    assert item['context']['kind'] == 'gap' and not item.get('context_alert')
    assert '补充观测' in item['summary'] and '未发现' not in item['summary']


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


@pytest.mark.parametrize('minutes', [10, 20])
@pytest.mark.parametrize('change', [
    dict(quality='possibly_obscured'), dict(quality='fixed_source'),
    dict(anomaly=False, consecutive=0, persistent=False), dict(consecutive=1, persistent=False),
])
def test_later_reading_changes_only_its_own_pixel_and_preserves_review(minutes, change):
    from generic_agents.industry_observation import _thermal_history
    incident = now()
    field = [{'findings': {'field': 'clear'}}]

    def reading(offset, pixel, **attrs):
        at = incident + timedelta(minutes=offset)
        context = project('thermal_anomaly', dict(_hotspot(at), **attrs), at)
        row = dict(observed_at=at.isoformat(), context=context, _pixel=pixel)
        relate(row, NORTH, SimpleNamespace(created_at=incident), followup=offset >= 15)
        return row

    updated = list(_thermal_history([reading(minutes, 'A', **change), reading(0, 'A')]))
    vote = combine(updated, field, None, has_location=True)
    assert len(updated) == 2 and updated[-1]['thermal_rechecked']
    assert not vote['sources'] and vote['conflict']
    separate = list(_thermal_history([reading(minutes, 'B', **change), reading(0, 'A')]))
    assert not separate[-1].get('thermal_rechecked')
    assert combine(separate, field, None, has_location=True)['sources'] == ['卫星热异常']


def test_same_time_does_not_establish_recheck_or_hide_new_independent_reading():
    from generic_agents.industry_observation import _thermal_history
    at = now()
    hot = _read('thermal_anomaly', _hotspot(at), at, at)
    cloudy = _read('thermal_anomaly', dict(_hotspot(at), cloud_masked=True), at, at)
    for pair in [(cloudy, hot), (hot, cloudy)]:
        views = list(_thermal_history([dict(row, _pixel='A') for row in pair]))
        assert all(not v.get('thermal_rechecked') and not v.get('thermal_update') for v in views)
        assert combine(views, [], None, has_location=True)['sources'] == ['卫星热异常']


def test_fusion_counts_aligned_modalities_once_and_keeps_unaligned_reports_for_review():
    stamp = now()
    thermal = _read('thermal_anomaly', _hotspot(stamp), stamp, stamp)
    camera = dict(verdict='alarm', source='camera', coverage='inside')
    sensor = dict(verdict='alarm', source='sensor')
    flight = dict(verdict='alarm', aligned=True, period='intake')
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
    from sqlalchemy.orm import Session
    from generic_agents.industry_incident_evidence import _check, _pin, _receipt
    from generic_agents.industry_preview import load_app
    from generic_agents.industry_task_models import IndustryTask
    from generic_agents.security import Principal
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
    lead = _ingest(client, sat, dict(_hotspot(now()), persistent=False, consecutive=1), age=0)
    engine().dispose()
    assert actor.post(path, json=stale).status_code == 409
    actor, updated = sign()
    after = updated['incident_evidence']
    assert any('核查期间热异常待复测' in it['summary'] for it in after['items'])
    assert after['token'] != before['token'] and after['fusion']['conflict']
    assert 'exclude' not in after['fire']['choices'] and 'recheck' in after['fire']['choices']
    invalid = _command(updated, 'advance', note='直接排除', fire_action='exclude', evidence_token=after['token'])
    assert actor.post(path, json=invalid).status_code == 409
    pending = _command(updated, 'advance', note='再次核查', fire_action='recheck', evidence_token=after['token'])
    _ingest(client, sat, dict(_hotspot(now()), persistent=False, consecutive=0, anomaly=False), age=0)
    engine().dispose()
    assert actor.post(path, json=pending).status_code == 409
    latest = sign()[1]['incident_evidence']
    assert latest['token'] != after['token'] and latest['fusion']['conflict']
    assert 'exclude' not in latest['fire']['choices'] and 'recheck' in latest['fire']['choices']
    submit('核对卫星发现的新热源', fire_action='recheck')
    submit('已核对热点位置，现场排除火情', findings={'field': 'clear'})
    submit('已核对原报警与卫星热源，确认排除', fire_action='exclude')
    closed = _ok(client.get(path))
    assert closed['status'] == 'completed'
    evidence = closed['incident_evidence']
    assert not evidence['changed'] and any('核查期间曾发现热异常' in it['summary'] for it in evidence['items'])
    assert any('复测未发现热异常' in it['summary'] for it in evidence['items'])
    # The archive still signs the original, not the refreshed display wording.
    owner = _ok(client.get('/api/me'))
    p = Principal(owner['user_id'], owner['workspace_id'], 'admin', '')
    with Session(engine()) as db:
        row = db.get(IndustryTask, path.rsplit('/', 1)[1])
        _, readings, changed = _check(db, p, load_app(db, p, row.app_id), row)
        raw = next(r for r in readings if r['observation_id'] == lead)
        assert not changed and '核查期间热异常待复测' in raw['summary']
        assert _receipt(db, row)['pins'][lead] == _pin(raw)
    _ingest(client, sat, dict(_hotspot(now()), quality='possibly_obscured'), age=0)
    _ingest(client, sat, _hotspot(now()), age=0)
    engine().dispose()
    archived = _ok(client.get(path))['incident_evidence']
    assert archived['token'] == evidence['token'] and archived['items'] == evidence['items']


def test_himawari_followup_rechecks_its_original_three_scans_after_correction(client, monkeypatch):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.models import Observation
    from tests import test_fire_himawari as h09

    # Keep all three passes inside the 30-minute observation window.
    h09.freeze_scans(monkeypatch, '2024-12-25T16:13:00+00:00')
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
    latest, second, first = [it for it in before['items'] if it['source'] == '卫星热红外']
    assert '核查期间连续 3 次热异常' in latest['summary'] and latest.get('satellite_received_at')
    assert all('核查期间曾发现热异常' in it['summary'] for it in (second, first))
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
            current, older = [it for it in changed['items'] if it['source'] == '卫星热红外']
            assert '热异常待复测' in current['summary'] and '曾发现热异常' in older['summary']
    assert len(evidence()['items']) == 1


@pytest.mark.parametrize(('cloud', 'text'), [
    (False, '复测未发现热异常，仍需核查地面情况'),
    (True, '复测可能有云层遮挡，需补充观测'),
])
def test_himawari_later_scan_updates_the_lead_without_clearing_it(client, monkeypatch, cloud, text):
    from dataclasses import replace
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.models import Observation
    from tests import test_fire_himawari as h09

    h09.freeze_scans(monkeypatch)
    slot = h09.worker._latest(now())
    app, ws, sensor, _, _ = h09.setup_watch(client)
    path = h09.place_fire(client, app, ws, sensor)
    _age_case(path, 75)
    h09.simulate(monkeypatch)
    acquire = h09.worker.thermal_sample

    def sample(b7, b13, stamp, *params):
        scan = acquire(b7, b13, stamp, *params)
        if stamp != slot:
            return scan
        return replace(scan, cloud_masked=True) if cloud else replace(
            scan, grid={**scan.grid, scan.pixel: (289., 288.)})

    monkeypatch.setattr(h09.worker, 'thermal_sample', sample)
    monkeypatch.setattr(h09.worker, 'now', lambda: at)

    def evidence():
        engine().dispose()
        return _ok(client.get(path))['incident_evidence']

    for index in (3, 2, 1, 0):
        if not index:
            before = evidence()
        at = slot + timedelta(minutes=13 - index*10)
        h09.due(ws)
        assert h09.worker.watch_once(ws)
        assert h09.verify_job(ws)['consecutive'] == (4-index if index else 0)

    after = evidence()
    assert after['token'] != before['token']
    latest, earlier = [it for it in after['items'] if it['source'] == '卫星热红外']
    assert '连续 3 次热异常' in earlier['summary']
    assert text in latest['summary'] and latest.get('satellite_received_at')
    assert latest['verdict'] == 'unknown' and not latest['triggered']
    assert after['fusion']['sources'] == ['烟雾传感器']
    assert any('同一像元'+text in t for t in after['fusion']['reasons'])
    assert '新的热源' not in after['fusion']['title']

    # Rejecting the latest scan removes that scan, not the earlier valid lead.
    with Session(engine()) as db:
        receipt = db.scalar(select(h09.Receipt).filter_by(workspace_id=ws, slot=slot))
        obs = db.get(Observation, receipt.observation_id)
    _ok(client.post('/api/observations/'+obs.id+'/verify', json=dict(
        decision='rejected', expected_version=obs.version, reason='复测图像不可用')))
    assert evidence()['items'] == before['items']


@pytest.mark.parametrize(('kind', 'label'), [
    ('cloud', '复测可能有云层遮挡'), ('quiet', '复测未发现热异常'),
    ('interrupted', '卫星观测中断'), ('solar', '太阳干扰')])
def test_intake_persistent_heat_loses_current_support_on_next_scan(client, monkeypatch, kind, label):
    from dataclasses import replace
    from tests import test_fire_himawari as h09

    h09.freeze_scans(monkeypatch)
    slot = h09.worker._latest(now())
    # Receive the third hot scan during intake, then advance the platform
    # clock for the later recheck. The worker and DB use distinct clocks.
    h09.freeze_scans(monkeypatch, (slot + timedelta(minutes=3)).isoformat())
    app, ws, sensor, url, _ = h09.setup_watch(client)
    # Keep the original smoke detector within its authorized freshness
    # interval across both passes, independently of the 15 min intake.
    _ok(client.put(url, json=dict(sensor, version=1, max_age_seconds=1800)))
    path = h09.place_fire(client, app, ws, sensor)
    _age_case(path, 10)
    h09.simulate(monkeypatch)
    acquire = h09.worker.thermal_sample

    def sample(b7, b13, stamp, *params):
        scan = acquire(b7, b13, stamp, *params)
        if stamp != slot:
            return scan
        if kind == 'solar':
            raise h09.worker.SolarInterference()
        if kind == 'interrupted':
            raise h09.worker.ObservationInterrupted()
        if kind == 'cloud':
            return replace(scan, cloud_masked=True)
        return replace(scan, grid={**scan.grid, scan.pixel: (289., 288.)})

    monkeypatch.setattr(h09.worker, 'thermal_sample', sample)
    monkeypatch.setattr(h09.worker, 'now', lambda: at)

    def evidence():
        engine().dispose()
        return _ok(client.get(path))['incident_evidence']

    for index in (3, 2, 1):
        at = slot + timedelta(minutes=13 - index*10)
        h09.due(ws)
        assert h09.worker.watch_once(ws)
        assert h09.verify_job(ws)['consecutive'] == 4-index
    before = evidence()
    assert '卫星热异常' in before['fusion']['sources']
    at = slot + timedelta(minutes=13)
    h09.freeze_scans(monkeypatch, at.isoformat())
    h09.due(ws)
    assert h09.worker.watch_once(ws)
    if kind in ('cloud', 'quiet'):
        assert h09.verify_job(ws)['consecutive'] == 0
    else:
        assert h09.status(client, url)['state'] == kind
        assert h09.count(ws) == 3
    after = evidence()
    assert after['token'] != before['token']
    assert after['fusion']['sources'] == ['烟雾传感器']
    assert any(label in text for text in after['fusion']['reasons'])
    assert '仍需核查' in after['fusion']['title']
    assert any('此前连续 3 次热异常' in it['summary'] for it in after['items'])
    assert sum(it['triggered'] for it in after['items']) == 1
    assert evidence()['token'] == after['token']
    if kind in ('interrupted', 'solar'):
        # A retry changes watch.state without delivering a replacement image.
        at += timedelta(minutes=10)
        def wait(*args):
            raise h09.worker.NotAvailable()
        monkeypatch.setattr(h09.worker, 'fetch', wait)
        h09.due(ws)
        assert h09.worker.watch_once(ws)
        assert evidence()['token'] == after['token']
        assert evidence()['fusion'] == after['fusion']


def test_latest_recheck_needs_a_live_lead_in_the_same_pixel(client, monkeypatch):
    from tests import test_fire_himawari as h09

    h09.freeze_scans(monkeypatch)
    app = smoke_app(client)
    p, grants, sensor, _ = _sources(client, app)
    queue = URL + '/' + app['id'] + '/tasks'
    sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
    sat['max_age_seconds'] = 600
    for binding in (sensor, sat):
        _ok(client.put(grants, json=binding))
    _ingest(client, sensor, dict(smoke_concentration=88))
    assert process_app(p.workspace_id, app['id'])
    item, = _ok(client.get(queue))['items']
    path = queue+'/'+item['id']
    place(client, path)
    _age_case(path)

    def thermal():
        evidence = _ok(client.get(path))['incident_evidence']
        return [it['summary'] for it in evidence['items'] if it['source'] == '卫星热红外']

    def read(age, **values):
        _ingest(client, sat, dict(_hotspot(now()-timedelta(seconds=age)), **values), age=age)

    read(590)
    read(500, quality='possibly_obscured', latitude=NORTH['lat']+.001)
    read(490, quality='missing', uncertainty_m=0)
    assert len(thermal()) == 1
    read(480, quality='possibly_obscured')
    read(470, persistent=False, consecutive=0, anomaly=False)
    latest, lead = thermal()
    assert '复测未发现热异常' in latest and '连续 3 次' in lead
    # The follow-up alone is not evidence once its only prior anomaly expires.
    h09.freeze_scans(monkeypatch, (now()+timedelta(seconds=20)).isoformat())
    assert not thermal()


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
    _ingest(client, sat, _hotspot(now()-timedelta(seconds=210)), age=210)
    prior = _ok(client.get(path))['incident_evidence']['items']
    assert len(prior) == 3
    cases = alert(91)
    assert len(cases) == 2
    other, = [case for case in cases if case['id'] != first['id']]
    second = queue+'/'+other['id']
    place(client, second)
    fresh = _ok(client.get(second))['incident_evidence']
    assert '卫星热异常' not in fresh['fusion']['sources']
    assert not any(it['source'] == '卫星热红外' for it in fresh['items'])
    assert _ok(client.get(path))['incident_evidence']['items'] == prior
    _ingest(client, sat, _hotspot(now()), age=0)
    assert _ok(client.get(path))['incident_evidence']['items'] == prior
    assert not any(it['source'] == '卫星热红外'
                   for it in _ok(client.get(second))['incident_evidence']['items'])
    _age_case(second, 20)
    _ingest(client, sat, _hotspot(now()-timedelta(seconds=1)))
    for case in (path, second):
        evidence = _ok(client.get(case))['incident_evidence']
        assert not any(it['source'] == '卫星热红外' for it in evidence['items'])
