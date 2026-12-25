"""Exercises an isolated PostgreSQL workspace. No field devices, SMS, or external dispatch."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from PIL import Image
import pytest
from sqlalchemy.orm import Session

from generic_agents import fire_radiometry as radiometry
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.fire_aircraft_pair import FlightImages
from generic_agents.models import now
from tests.test_fire_flight_images import prepare, submit
from tests.test_industry_aircraft_gateway import site  # noqa: F401
from tests.test_industry_flight_routes import _fire_app
from tests.test_setup_trial import _ok

FORMAT = 'u16le-640x512-k004-v1'


def frames():
    # Public pixels only on opt-in isolated runs. The transaction uses the fixture's own clock.
    if directory := os.getenv('GA_IGNITE_CLOCK'):
        from scripts import fire_uav_radiometry as replay
        root = Path(directory).resolve()
        rgb, raw, reading = replay.pair(root, replay.load(root)[39])
        assert reading == {'peak_c':189.57, 'pixels_80c':8187}
        original = Image.open(io.BytesIO(rgb))
    else:
        original = Image.new('RGB',radiometry.SIZE,'green')
        raw = b'0-'*8187 + b'\x10\x1d'*(640*512-8187)
    stream = io.BytesIO()
    original.save(stream,'JPEG',quality=95)
    return stream.getvalue(),raw


def upload(receipt, photos, at):
    body = prepare(receipt, photos, at)
    body['images']['thermal_format'] = FORMAT
    evidence = dict(visible_at=at.isoformat(),thermal_at=at.isoformat(),thermal_format=FORMAT,
                    visible_sha=hashlib.sha256(photos[0]).hexdigest(),
                    thermal_sha=hashlib.sha256(photos[1]).hexdigest())
    body['receipt']['evidence_digest'] = digest(['flight-images-v1',receipt['status'],receipt['task_id'],
        receipt['request_id'],receipt['device_id'],receipt['route_digest'],receipt['finding'],evidence])
    return body


def test_exact_break_and_bad_depth():
    def repeat(n):
        return n.to_bytes(2,'little')*(640*512)
    frame = b'\x7d\x22'+repeat(8828)[2:]  # 8829, then 8828
    assert radiometry.reading(frame)=={'peak_c':80.01,'pixels_80c':1}
    color = radiometry.render(frame)
    red,green,blue=color.getpixel((0,0))
    assert red==255 and 50<=green<=60 and blue==18
    assert len(set(color.getpixel((1,0))))==1
    for invalid in (frame[:-2], frame+b'00',repeat(0),repeat(65535),repeat(4999),repeat(25001)):
        with pytest.raises(ValueError):
            radiometry.reading(invalid)
    assert radiometry.reading(repeat(5000))['peak_c']==-73.15
    assert radiometry.reading(repeat(25000))['pixels_80c']==640*512


@pytest.mark.parametrize('site',[_fire_app],indirect=True)
@pytest.mark.parametrize('allowed',[False, True])
def test_measurement_follows_the_frame_and_flight_grant(
        client,site,allowed,account,tmp_path,monkeypatch):  # noqa: F811
    machine,path,manage,issue,service,_ = site
    landed = submit(client,site,thermal_format=FORMAT if allowed else None)
    receipt = {k:landed[k] for k in ('request_id','task_id','device_id','route_digest','finding')}
    receipt['status']='observed'
    pictures = frames()
    at = now()
    body = upload(receipt,pictures,at)
    endpoint = service+'/flight-images'

    def evidence():
        return _ok(client.get(path))['incident_evidence']

    before = evidence()['token']
    if not allowed:
        assert machine.post(endpoint,json=body).status_code==403
        assert evidence()['token']==before
        return
    for invalid in ('png','raw',None):
        bad = dict(body,images=dict(body['images'],thermal_format=invalid))
        assert machine.post(endpoint,json=bad).status_code==422
    modified = base64.b64encode(b'\x12\x1d'+pictures[1][2:]).decode()
    assert machine.post(endpoint,json=dict(body,images=dict(body['images'],thermal=modified))).status_code==409
    assert evidence()['token']==before
    _ok(machine.post(endpoint,json=body))
    engine().dispose()
    current = evidence()
    assert current['token']!=before and current['fusion']['sources'].count('无人机')==1
    pair = current['flight_images']
    assert pair['thermal_reading']=={'peak_c':189.57,'pixels_80c':8187}
    assert 'thermal_sha' not in pair
    url=path+'/flight-images/'+pair['id']+'/'
    hashes=[]
    for channel in ('visible','thermal'):
        res=client.get(url+channel)
        assert res.status_code==200 and 'no-store' in res.headers['cache-control']
        hashes.append(hashlib.sha256(res.content).hexdigest())
        with Image.open(io.BytesIO(res.content)) as image:
            assert image.format=='PNG' and image.size==(640,512) and not image.info
            if channel=='thermal':
                assert sum(r==255 and b==18 for r,g,b in image.getdata())==8187
    with Session(engine()) as db,db.begin():
        record = db.get(FlightImages,pair['id'])
        assert record.thermal==pictures[1]
        record.thermal=b'broken'
    engine().dispose()
    assert client.get(url+'thermal').status_code==404
    assert 'thermal_reading' not in evidence()['flight_images']
    assert client.get(url+'visible').status_code==200
    _ok(machine.post(endpoint,json=body))
    engine().dispose()
    assert evidence()['flight_images']==pair
    assert hashlib.sha256(client.get(url+'thermal').content).hexdigest()==hashes[1]
    assert _ok(client.get(path+'/aircraft'))['status']=='flying'

    if python := os.getenv('GA_PLAYWRIGHT_PYTHON'):
        from tests.test_fire_hint_browser import _workbench
        workspace = _ok(client.get('/api/me'))['workspace_id']
        with _workbench((workspace,path.split('/tasks/')[0],None,None,None),monkeypatch) as desk:
            data=[desk,*account[:2],str(tmp_path),hashes,'最高表观温度 189.6 °C 8,187 个像素达到 80 °C']
            subprocess.run([python,str(Path(__file__).with_name('flight_pair_browser.py'))],
                           input=json.dumps(data),text=True,check=True,timeout=90)
        engine().dispose()
    _ok(client.post(manage,json=dict(request_id=str(uuid4()),revision=1,enabled=False,
                                      release_id=issue['release_id'])))
    engine().dispose()
    assert 'flight_images' not in evidence()
    assert client.get(url+'thermal').status_code==404
    assert machine.post(endpoint,json=body).status_code in (403,409)
