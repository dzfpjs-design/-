"""A calibrated pair is optional, per service, and bound to the actual image receipt."""
import hashlib
import io
import json
import os
from datetime import timedelta
from pathlib import Path
import subprocess

import pytest
from PIL import Image
from sqlalchemy.orm import Session

from generic_agents import fire_aircraft_pair as pairs
from generic_agents.contracts import digest
from generic_agents.db import engine
from generic_agents.fire_pair_registration import Exposure, Profile
from generic_agents.models import now
from tests.test_fire_flight_images import submit, prepare
from tests.test_industry_aircraft_gateway import site  # noqa: F401
from tests.test_industry_flight_routes import _fire_app
from tests.test_setup_trial import _ok

# Research fixture only, from the project's published H20T calibration. Never
# auto-assign it based on a particular aircraft name or an image's dimensions.
# https://github.com/ConcordiaNAVlab/early_wildfire_perception/tree/348aed7557f8ac14d504497a0828e50509df1392/align_ir_rgb
PROFILE = dict(visible_size=[960,770], thermal_size=[960,770], max_skew_ms=20,
               affine=[.80892,.00365467,109.598,-.00703363,.800454,45.114],
               parallax=[73.0345,-19.277], near_m=17.1,far_m=51.2)
CAL = Profile.model_validate(PROFILE)
CAPTURE = dict(profile_sha256=CAL.pin, depth_m=17.1)
SOURCE = ['154ccff060d1a6c7d9bc27b27e35abb9885159c63f09e079cfaec8a02b639edc',
          '56ac7bc44314d4cb538775dc09b94bcb68876d2d99b08e7793e725ea8665da86']


def frames():
    # Material from the controlled M300 outdoor experiment. Isolated test
    # clock, not a claim that shutter times, depth, or live service are verified.
    root = os.getenv('GA_PAIR_M300')
    output = []
    for i, channel in enumerate(['rgb','ir']):
        if root:
            data = (Path(root)/channel/'0.png').read_bytes()
            assert hashlib.sha256(data).hexdigest() == SOURCE[i]
            image = Image.open(io.BytesIO(data)).convert('RGB')
        else:
            image = Image.new('RGB',(960,770),('green','blue')[i])
        buf = io.BytesIO()
        image.save(buf,format='JPEG',quality=95)
        output.append(buf.getvalue())
    return output


def map_point(affine, x, y):
    a,b,c,d,e,f = affine
    return a*x+b*y+c,d*x+e*y+f


def test_profile_uses_pixel_centres_and_measured_range():
    capture = Exposure(**CAPTURE)
    sizes = ((960,770),(960,770))
    limits = timedelta(milliseconds=20)
    maps = CAL.map_pair(capture,sizes,-limits)
    x,y = (761+.5)/960, (339+.5)/770
    u,v = map_point(maps['forward'], x,y)
    assert (u*960-.5,v*770-.5) == pytest.approx((
        .80892*761+.00365467*339+109.598+73.0345/17.1,
        -.00703363*761+.800454*339+45.114-19.277/17.1))
    assert map_point(maps['reverse'],u,v) == pytest.approx((x,y))
    assert CAL.map_pair(capture,sizes,limits+timedelta(microseconds=1)) is None
    assert CAL.map_pair(capture,((960,770),(770,960)),limits) is None
    for override in (dict(affine=[1,0,0,1,0,0]),dict(affine=[1,0,0,0,-1,0]),
                     dict(near_m=52),dict(far_m=float('nan')),dict(parallax=[True,0]),
                     dict(parallax=[1,50000]),dict(max_skew_ms=101)):
        with pytest.raises(ValueError):
            Profile.model_validate({**PROFILE,**override})


def register(body, shift=0, **fields):
    images = dict(body['images'],registration={**CAPTURE,**fields})
    if shift:
        from datetime import datetime
        images['thermal_at'] = (datetime.fromisoformat(images['thermal_at'])+
                                timedelta(milliseconds=shift)).isoformat()
    details = pairs.Images.model_validate(images).decode()[2]
    base = body['receipt']
    proof = digest(['flight-images-v1',base['status'],base['task_id'],base['request_id'],
                    base['device_id'],base['route_digest'],base['finding'],details])
    return dict(receipt=dict(base,evidence_digest=proof),images=images)


@pytest.mark.parametrize('site', [_fire_app], indirect=True)
@pytest.mark.parametrize('mode', ['absent','wrong_size','enabled','landed'])
def test_bound_mapping(client, site, mode, account, tmp_path, monkeypatch):  # noqa: F811
    machine,path,manage,issue,service,config = site
    catalogue = json.loads(config.read_text())
    if mode != 'absent':
        profile = {**PROFILE}
        if mode == 'wrong_size':
            profile.update(thermal_size=[1024,768])
        catalogue['services'][0].update(registration=profile)
        config.write_text(json.dumps(catalogue))
    landed = submit(client,site)
    report = {k:landed[k] for k in ('request_id','task_id','device_id','route_digest','finding')}
    report['status'] = 'observed'
    endpoint = service+'/flight-images'
    pair = frames()
    unsigned = prepare(landed if mode=='landed' else report, pair, now())
    upload = register(unsigned)
    def evidence():
        return _ok(client.get(path))['incident_evidence']
    if mode == 'absent':
        assert machine.post(endpoint,json=upload).status_code == 403
        _ok(machine.post(endpoint,json=unsigned))
        assert 'registration' not in evidence()['flight_images']
        return
    if mode == 'wrong_size':
        mismatch = register(unsigned,profile_sha256=Profile(**profile).pin)
        assert machine.post(endpoint,json=mismatch).status_code == 422
        assert 'flight_images' not in evidence()
        return
    if mode == 'landed':
        _ok(machine.post(service+'/receipt',json=upload['receipt']))
    before = evidence()['token']
    for wrong in (dict(profile_sha256='0'*64),dict(depth_m=17),dict(depth_m=52),dict(shift=21)):
        assert machine.post(endpoint,json=register(unsigned,**wrong)).status_code == 422
    tampered = dict(upload,images=register(unsigned,depth_m=42)['images'])
    assert machine.post(endpoint,json=tampered).status_code == 409
    assert evidence()['token'] == before
    _ok(machine.post(endpoint,json=upload))
    engine().dispose()
    shown = evidence()['flight_images']
    assert 'thermal_reading' not in shown
    expected = CAL.map_pair(Exposure(**CAPTURE),((960,770),(960,770)),timedelta())
    assert shown['registration'] == expected
    from generic_agents.industry_aircraft_gateway import IndustryAircraftOrder
    with Session(engine()) as db, db.begin():
        order = db.query(IndustryAircraftOrder).filter_by(task_id=landed['task_id']).one()
        original = order.data
        flight = original['flight_observation']
        images = flight['images']
        altered = dict(images,registration=dict(images['registration'],depth_m=40.0))
        order.data = dict(original,flight_observation=dict(flight,images=altered))
    engine().dispose()
    assert 'registration' not in evidence()['flight_images']
    with Session(engine()) as db, db.begin():
        order = db.query(IndustryAircraftOrder).filter_by(task_id=landed['task_id']).one()
        order.data = original
    with Session(engine()) as db, db.begin():
        db.get(pairs.FlightImages,shown['id']).thermal = b'broken'
    engine().dispose()
    assert 'registration' not in evidence()['flight_images']
    _ok(machine.post(endpoint,json=upload))
    engine().dispose()
    assert evidence()['flight_images'] == shown
    if mode == 'enabled' and (python := os.getenv('GA_PLAYWRIGHT_PYTHON')):
        from tests.test_fire_hint_browser import _workbench
        workspace = _ok(client.get('/api/me'))['workspace_id']
        with _workbench((workspace,path.split('/tasks/')[0],None,None,None),monkeypatch) as desk:
            data=[desk,*account[:2],str(tmp_path),expected]
            subprocess.run([python,str(Path(__file__).with_name('flight_registration_browser.py'))],
                           input=json.dumps(data),text=True,check=True,timeout=85)
    catalogue = json.loads(config.read_text())
    catalogue['services'][0]['registration']['near_m'] = 16
    config.write_text(json.dumps(catalogue))
    engine().dispose()
    assert 'flight_images' not in evidence()
    assert client.get(path+'/flight-images/'+shown['id']+'/thermal').status_code == 404
