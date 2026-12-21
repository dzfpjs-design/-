"""Isolated worker, DB, API and authorization tests for paired AHI frames."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_himawari as ahi
from generic_agents.db import engine
from generic_agents.fire_hsd import _pixel
from generic_agents.fire_thermal import ThermalSample
from generic_agents.models import Membership, now
from tests import test_fire_himawari as origin
from tests.test_setup_trial import _ok


def test_scoped_frames_are_bounded_and_fail_closed(client, monkeypatch):
    origin.freeze_scans(monkeypatch)
    _, ws, _, url, body = origin.setup_watch(client)
    worker = origin.worker
    initial = worker._latest(now()) + timedelta(minutes=13)
    t = initial

    def sample(b07, b13, slot, satellite, lat, lon):
        x, y = _pixel(lat, lon)
        stamp = slot + timedelta(minutes=3)
        grid = {(i, j): (280., 278.) for i in range(x-10, x+11) for j in range(y-10, y+11)}
        grid[x-10, y-10] = (288.128, 285.242)
        grid[x+10, y+10] = None
        return ThermalSample(satellite, (x,y), stamp, stamp, lat, lon, 1800, grid)

    for module in (worker, ahi):
        monkeypatch.setattr(module, 'now', lambda: t)
    monkeypatch.setattr(worker, 'fetch', lambda slot, seg, band: str(band).encode())
    monkeypatch.setattr(worker, 'thermal_sample', sample)
    origin.due(ws)
    older = None
    for step in (0,1,2,4,5):
        t = initial + timedelta(minutes=10*step)
        assert worker.watch_once(ws)
        assert 'infrared' not in origin.status(client, url)
        origin.verify_job(ws)
        key = origin.status(client, url)['infrared']
        link = f'{url}/himawari/{key}/images'
        data = _ok(client.get(link))
        grid = data['current']['grid']
        assert grid[0] == [288.13, 285.24] and grid[220] == [280, 278] and grid[440] is None
        assert not {'observation_id', 'pixel', 'slot'}.intersection(data['current'])
        assert (data['previous'] is None) == (step in (0,4))
        if older:
            assert client.get(older).status_code == 404
        older = link
        with Session(engine()) as db:
            watch = db.scalar(select(origin.Watch).filter_by(workspace_id=ws))
            assert len(watch.data['images']) == 1 + int(step not in (0,4))
    assert client.get(link.replace(key,str(uuid4()))).status_code == 404

    def change_role(role):
        with Session(engine()) as db, db.begin():
            db.scalar(select(Membership).filter_by(workspace_id=ws)).role = role

    change_role('viewer')
    assert client.get(link).status_code == 403
    change_role('admin')
    assert _ok(client.get(link)) == data
    for index in (1,0):
        with Session(engine()) as db, db.begin():
            watch = db.scalar(select(origin.Watch).filter_by(workspace_id=ws))
            cache = watch.data['images'].copy()
            cache[index] = dict(cache[index], grid=[None]*441)
            watch.data = dict(watch.data, images=cache)
        if index:
            assert _ok(client.get(link)) == dict(data,previous=None)
        else:
            state = origin.status(client,url)
            assert state['state'] == 'processed' and 'infrared' not in state
            assert client.get(link).status_code == 404
    t += timedelta(minutes=10)
    assert worker.watch_once(ws)
    origin.verify_job(ws)
    key = origin.status(client, url)['infrared']
    link = f'{url}/himawari/{key}/images'
    assert _ok(client.get(link))['previous'] is None
    _ok(client.put(url,json=dict(body,version=1,bound=False)))
    assert client.get(link).status_code == 404
    with Session(engine()) as db:
        assert 'images' not in db.scalar(select(origin.Watch).filter_by(workspace_id=ws)).data
    _ok(client.put(url,json=dict(body,version=2,bound=True)))
    assert client.get(link).status_code == 404
