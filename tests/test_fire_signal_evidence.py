"""An alarm is delivered even when the camera only sent a loss card."""
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_fusion import combine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_worker import process_workspace
from tests.test_industry_observation import _ingest
from tests.test_industry_video import process, sample, station
from tests.test_setup_trial import _ok


def test_missing_frame_is_not_corroboration():
    sensor = dict(source='sensor', verdict='alarm')
    camera = dict(source='camera', verdict='alarm', coverage='inside', signal_missing=True)
    result = combine([sensor, camera], [], None, has_location=True)
    assert result['sources'] == ['烟雾传感器'] and '多类' not in result['title']
    assert any('现场画面' in text for text in result['reasons'])
    # The missing frame must not invalidate a distinct usable frame.
    other = dict(camera, signal_missing=False)
    assert '多类' in combine([sensor, camera, other], [], None, has_location=True)['title']


@pytest.mark.parametrize('sensor_first', [False, True])
def test_loss_preserves_alarm_but_not_a_vote_or_shared_dispatch(client, station, monkeypatch, sensor_first):
    wid, url, current, _, sensor = station
    warning = worker.infer()[0]
    monkeypatch.setattr(worker, 'infer', lambda *args: [dict(warning, signal_missing=True, visibility='limited')])

    def sensor_alert():
        identity = _ingest(client, sensor, {'smoke_concentration': 87})
        process_workspace(wid)
        return identity

    if sensor_first:
        other = sensor_alert()
    assert worker.watch_once(wid)
    identity = current()['frame']['signal']
    process(wid)
    if not sensor_first:
        other = sensor_alert()
    engine().dispose()
    with Session(engine()) as db:
        tasks = {r.signal_id: r.task_id for r in db.scalars(
            select(IndustryAlarm).filter_by(workspace_id=wid))}
    assert tasks[other] != tasks[identity]
    camera, = [feed for feed in _ok(client.get(url+'/operations'))['feeds'] if feed['source']=='camera']
    assert camera['state']=='picture_limited' and camera['picture_issue']=='信号中断'
    path = url + '/tasks/' + tasks[identity]
    task = _ok(client.get(path))
    _ok(client.post(path + '/place', json=dict(version=task['version'], revision=0,
        request_id=str(uuid4()), latitude=24.009, longitude=117., reason='巡护点定位')))
    evidence = _ok(client.get(path))['incident_evidence']
    frame, = [r for r in evidence['items'] if r.get('frame') == identity]
    assert frame['origin'] and frame['triggered'] and frame['verdict'] == 'unknown'
    assert frame['coverage'] != 'inside' and '未收到现场画面' in frame['assessment']
    assert '摄像头' not in evidence['fusion']['sources']
    assert client.get(path + '/frames/' + identity).content == sample()[0][1]
