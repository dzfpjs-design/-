"""Concurrent camera uploads through loopback HTTP to an isolated, staffed application."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import threading
import time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Entity, Observation, now
from tests.test_fire_alert_arrival_browser import _duty_browser
from tests.test_fire_obscured_evidence import picture
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish


@contextmanager
def runner(workspace, directory, *, trace=False, dedicated_video=False):
    # Use the normal polling loop and job commits, never an operator's database.
    url = make_url(os.environ['GA_DATABASE_URL'])
    assert url.host == '127.0.0.1' and url.database.startswith('ga_test_')
    assert str(engine().url) == str(url)
    env = dict(os.environ, GA_STORAGE_DIR=str(settings().storage_dir))
    with (directory/'worker.log').open('w') as output:
        args = (['tests.fire_wire_capture',workspace,str(directory)] if trace else
                ['generic_agents.industry_worker','--workspace',workspace])
        if dedicated_video:
            assert not trace
            args.append('--dedicated-video')
        proc = subprocess.Popen([sys.executable, '-m', *args], env=env, stdout=output, stderr=output)
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)


def devices(client, url, *, count=9):
    endpoint = url+'/observation-grants'
    options = _ok(client.get(endpoint))
    first, = [g for g in options['grants'] if g['source']=='camera' and g['bound']]
    with Session(engine()) as db:
        package = db.get(Entity,first['entity_id']).schema_capability_id
    for i in range(count):
        if i == 0:
            entity, source, name = first['entity_id'], first['source_id'], first['subject']
        else:
            name = f'北区第{i+10}号林班'
            entity = _ok(client.post('/api/entities', json=dict(package_id=package, entity_type='site',
                external_id=name, attributes={'name':name,'temperature':24})))['id']
            source = publish(client, manifest('source', name='hill_view_'+str(i),
                allowed_agent_roles=['perception'], description='山地摄像头', execution={'adapter':'upload'},
                specification={'source_type':'camera', 'timezone':'Asia/Shanghai'}))['id']
            _ok(client.put(endpoint,json=dict(entity_id=entity, source_id=source, source='camera',
                extractor_id=first['extractor_id'], metric='smoke_probability', threshold=.5,
                max_age_seconds=300, version=0, bound=True)))
        yield name, dict(entity_id=entity, source_id=source, extractor_id=first['extractor_id'],
                         release_id=options['release_id'], startup_mode='automatic',
                         smoke_probability=.81, request_id=str(uuid4()))


@pytest.mark.skipif(os.getenv('GA_FIRE_BURST_BROWSER')!='1' or not os.getenv('GA_PLAYWRIGHT_PYTHON'),
                    reason='Opt in to a loopback gateway burst with a dedicated industry worker')
def test_nine_simultaneous_camera_uploads_and_one_signature(client, account, monkeypatch, tmp_path):
    for station in _station(client,account):
        wid, url, _, change, _ = station
        _ok(change('stop'))
        cameras = dict(devices(client, url))
        assert len(cameras) == 9
        ready = threading.Barrier(len(cameras)+1, timeout=15)
        with _duty_browser(client, account, station, monkeypatch, tmp_path, subjects=list(cameras)) as (actor, browser):
            site = settings().allowed_origins
            assert site.startswith('http://127.0.0.1:')
            cookies = dict(client.cookies)
            headers = {key:client.headers[key] for key in ('X-CSRF-Token','X-Workspace-ID')}

            def upload(i, report):
                image = picture(20+20*i)
                with httpx.Client(base_url=site, trust_env=False, cookies=cookies, headers=headers, timeout=30) as sender:
                    ready.wait()
                    stamp = now()
                    evidence = _ok(sender.post('/api/evidence', content=image, headers={'content-type':'image/jpeg'}))
                    body = dict(**report, evidence_id=evidence['id'], sha256=evidence['sha256'],
                                observed_at=stamp.isoformat())
                    saved = _ok(sender.post(url+'/camera-reports', json=body))
                    assert _ok(sender.post(url+'/camera-reports', json=body)) == saved
                    return saved['id'], stamp

            with runner(wid, tmp_path) as worker, ThreadPoolExecutor(len(cameras)) as pool:
                results = [pool.submit(upload,i,report) for i,report in enumerate(cameras.values())]
                ready.wait()
                stamps = dict(f.result() for f in results)
                assert len(stamps) == len(cameras)
                while not (tmp_path/'visible').exists():
                    assert worker.poll() is None and browser.poll() is None
                    assert (now()-min(stamps.values())).total_seconds() < 60
                    time.sleep(.02)
                visible = datetime.fromtimestamp((tmp_path/'visible').stat().st_mtime, timezone.utc)
                assert browser.wait(timeout=25)==0

        engine().dispose()
        with Session(engine()) as db:
            rows = db.execute(select(IndustryTask,Observation).join(IndustryAlarm,
                IndustryAlarm.task_id==IndustryTask.id).join(Observation,Observation.id==IndustryAlarm.signal_id)
                .where(IndustryAlarm.workspace_id==wid)).all()
            assert len(rows)==9 and {obs.id for _,obs in rows}==set(stamps)
            assert {task.subject for task,_ in rows}==set(cameras)
            signed, = [task for task,_ in rows if task.accepted_at]
            assert signed.accepted_by==actor and signed.subject==next(iter(cameras))
            assert sum(task.status=='pending' for task,_ in rows)==8
            assert all(stamps[obs.id]==obs.observed_at and task.urgent for task,obs in rows)
            timings = dict(max_receive=max((o.created_at-o.observed_at).total_seconds() for _,o in rows),
                           max_open=max((t.created_at-o.observed_at).total_seconds() for t,o in rows),
                           all_visible=(visible-min(stamps.values())).total_seconds())
            (tmp_path/'burst.json').write_text(json.dumps(timings))
            assert 0 < timings['max_receive'] <= timings['max_open'] <= timings['all_visible'] <= 30
