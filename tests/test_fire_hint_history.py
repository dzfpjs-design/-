"""Authenticated camera intake, previous manual reviews and withdrawals in a disposable workspace."""
from datetime import datetime,timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
import re
from pathlib import Path
from random import Random
import subprocess
import sys

import pytest
from PIL import Image,ImageChops
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import models
from generic_agents.config import settings
from generic_agents.fire_history_scene import comparable,descriptor
from generic_agents.fire_review import FireFrame
from generic_agents.fire_sampling import SpotFrame
from generic_agents.industry_worker import process_app
from tests.test_fire_hint_browser import _workbench
from tests.test_fire_review import _change,_endpoint
from tests.test_industry_tasks import _post
from tests.test_industry_video import _station,engine,process,station,worker
from tests.test_setup_trial import _ok

BOX = [.45,.4,.54,.50]
KEYS = ('5e0adcd3f7efd42e6226908913a92033bb8993d485de1bd98b2e0812534ff6d2',
        '5eb794352cb96ab701034bfe64ba6f6876a9b48adf4f9cd2a3159f000ee3aa6f',
        '379b1cb538138dd59a7b0aca890143b0749016212d248884dcd9de079d5ec04f')


def jpeg(image):
    buf = BytesIO()
    image.save(buf,'JPEG',quality=92)
    return buf.getvalue()


def scene(step):
    landscape = Image.frombytes('L',(384,256),Random(774).randbytes(384*256))
    landscape.paste(100+step*42,(172,100,206,130))
    return landscape


def test_history_needs_independent_structure():
    current = descriptor(jpeg(scene(2)))
    baseline = jpeg(scene(2))
    annotated = baseline[:2]+b'\xff\xfe\x00\x06note'+baseline[2:]
    assert annotated != baseline and descriptor(annotated)==current
    assert not comparable(current,descriptor(annotated),BOX,BOX)
    for old in [scene(0),scene(1)]:
        assert comparable(current,descriptor(jpeg(old)),BOX,BOX)
        assert not comparable(current,descriptor(jpeg(old)),BOX,[.1,.15,.25,.27])
        assert not comparable(current,descriptor(jpeg(ImageChops.offset(old,6,0))),BOX,BOX)
    blank = descriptor(jpeg(Image.new('RGB',(384,256),'gray')))
    assert not comparable(blank,blank,BOX,BOX)
    assert descriptor(jpeg(Image.new('L',(15,24)))) is None


@pytest.fixture()
def clock(monkeypatch):
    # Advance the isolated application's receipt clock. Never edit stored proof or image bytes.
    # A login issued on day one must still be valid against the database's real UTC clock.
    monkeypatch.setattr(settings(),'session_hours',72)
    class Clock(datetime):
        offset = -176879

        @classmethod
        def now(cls,tz=None):
            return datetime.now(tz)+timedelta(seconds=cls.offset)
    monkeypatch.setattr(models,'datetime',Clock)
    database_time = worker.media_monitor.clock
    monkeypatch.setattr(worker.media_monitor,'clock',lambda db: database_time(db)+timedelta(seconds=Clock.offset))
    return Clock


def close_alarm(client,staff,path,wid,url):
    for _ in range(12):
        row = _ok(client.get(path))
        if row['status']=='completed':
            return
        if (row.get('automation') or {}).get('state')=='queued':
            assert process_app(wid,url.split('/')[-1])
            continue
        actor = client if row['can_handle'] else staff
        stage = row['coordination']['stage']
        extra = {}
        if stage in ('field','observe'):
            extra['findings'] = {'field' if stage=='field' else 'camera':'clear'}
        if row['status']=='pending':
            _post(actor,path,row,'accept')
        accepted = _ok(actor.get(path))
        fire = (accepted.get('incident_evidence') or {}).get('fire')
        if fire or stage=='decide':
            extra.update(evidence_token=accepted['incident_evidence']['token'])
        if stage=='decide':
            extra['fire_action']='exclude' if 'exclude' in fire['choices'] else 'recheck'
        note = '请再次核对现场。' if extra.get('fire_action')=='recheck' else '已核对画面与现场记录，未见烟雾。'
        _post(actor,path,accepted,'advance',note=note,**extra)
    raise AssertionError('alarm did not close')


def browser(active,monkeypatch,account,*photos):
    with _workbench(active,monkeypatch) as desk:
        args = [desk,account[0],account[1],*photos]
        subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],'-B','-m','tests.fire_history_browser'],
                       input=json.dumps(args),text=True,check=True,timeout=115)


def sample_overlap(wid,raw):
    # Re-use just this private fixture's image in a separate spot-check record.
    with Session(engine()) as db,db.begin():
        key = sha256(raw).hexdigest()
        item, = db.scalars(select(FireFrame).filter_by(workspace_id=wid)
                           .where(FireFrame.data['sha'].as_string()==key))
        sample = SpotFrame(workspace_id=wid,scope=item.scope,observed=item.observed,
                           image=raw,sha=key,data={})
        db.add(sample)
        db.flush()
        return sample.id


def exercise(active,client,account,monkeypatch,clock,photos,*,real=False,new_smoke=False):
    wid,url,current,change,_ = active
    path = _endpoint(url,current)
    ids = []
    for n,raw in enumerate(photos):
        clock.offset = (-602525,-521144,0)[n] if new_smoke else (-176879,-95498,0)[n]

        def capture(gateway,channel,validate,seconds):
            validate()
            return [(models.now(),raw)]

        monkeypatch.setattr(worker,'capture',capture)
        if not real:
            def infer(*args):
                return [dict(smoke_probability=.7 if n<2 else .35,secondary_score=.81,box=BOX,follow_up_box=BOX,
                             secondary_box=BOX,follow_up=False,support_count=1,alarm=n<2,
                             visibility='detail',category='alert' if n<2 else 'weak',reason='烟雾疑点')]
            monkeypatch.setattr(worker,'infer',infer)
        assert worker.watch_once(wid)
        process(wid)
        if n<2 or new_smoke:
            assert current()['latest']['alarm']
            task, = (t for t in _ok(client.get(url+'/tasks'))['items'] if t['status']!='completed')
            route = url+'/tasks/'+task['id']
            evidence = _ok(client.get(route))['incident_evidence']
            active_frame, = [i for i in evidence['items'] if i.get('origin')]
            assert active_frame.get('can_compare_days'), sorted(active_frame)
            endpoint = route+'/frames/'+active_frame['frame']+'/history'
            assert current.staff.get(endpoint).status_code in (403,404)
            prior = _ok(client.get(endpoint))
            assert len(prior['matches'])==n and not prior['limited']
            if n:
                first_photo = endpoint+'/'+prior['matches'][0]['image']
                assert client.get(first_photo).content==photos[n-1]
                assert current.staff.get(first_photo).status_code in (403,404)
                if not real:
                    sample = sample_overlap(wid,raw)
                    assert client.get(first_photo).status_code==404
                    with Session(engine()) as db,db.begin():
                        db.delete(db.get(SpotFrame,sample))
            if n==2:
                assert real and new_smoke
                assert len(_ok(client.get(url+'/tasks'))['items'])==3
                assert [item['label'] for item in prior['matches']]==['clear','clear']
                for item,old in zip(prior['matches'],photos[1::-1],strict=True):
                    assert client.get(endpoint+'/'+item['image']).content==old
                if os.getenv('GA_HISTORY_ALARM'):
                    browser(active,monkeypatch,account,sha256(raw).hexdigest(),list(KEYS[1::-1]),
                            active_frame['smoke_regions'][0]['box'],task['id'])
                engine().dispose()
                after = _ok(client.get(route))
                assert after['incident_evidence']['token']==evidence['token']
                assert after['status']!='completed' and current()['latest']['alarm']
                assert prior==_ok(client.get(endpoint))
                assert _ok(client.get(path))['frames']==[]
                return
            if real and os.getenv('GA_HISTORY_ALARM') and not new_smoke:
                browser(active,monkeypatch,account,KEYS[n],list(KEYS[:n]),
                        active_frame['smoke_regions'][0]['box'],task['id'])
                assert evidence['token']==_ok(client.get(route))['incident_evidence']['token']
            close_alarm(client,current.staff,route,wid,url)
            assert client.get(endpoint).status_code==404
            if n:
                assert client.get(first_photo).status_code==404
            pending, = _ok(client.get(path))['frames']
            ids.append(pending['id'])
            _change(client,path,'label',label='clear',frame_id=ids[-1])
    assert not current()['latest']['alarm']
    assert len(_ok(client.get(url+'/tasks'))['items'])==2
    engine().dispose()
    pending, = _ok(client.get(path+'?view=hints'))['frames']
    assert pending['label'] is None and pending['review_cue']
    target = path+'/hint/'+pending['id']+'/history'
    assert current.staff.get(target).status_code==403
    response = client.get(target)
    records = _ok(response)
    assert 'no-store' in response.headers['cache-control']
    assert not records['limited'] and len(records['matches'])==2,records
    links = [target+'/'+item['image'] for item in records['matches']]
    for link,original in zip(links,photos[1::-1],strict=True):
        response = client.get(link)
        assert 'no-store' in response.headers['cache-control']
        assert response.content==original
        assert current.staff.get(link).status_code==403
    assert client.get(target+'/'+'a'*64).status_code==404
    if real:
        browser(active,monkeypatch,account,KEYS[2],KEYS[1::-1],pending['review_cue'])
        assert _ok(client.get(target))==records
    with Session(engine()) as db,db.begin():
        old = db.get(FireFrame,ids[0])
        feature = old.data['features']
        old.data = {**old.data,'features':dict(feature,support_count=40)}
    assert client.get(links[1]).status_code==404
    limited = _ok(client.get(target))
    assert limited['limited'] and len(limited['matches'])==1
    with Session(engine()) as db,db.begin():
        old = db.get(FireFrame,ids[0])
        old.data = {**old.data,'features':feature}
    _change(client,path,'label',label='uncertain',frame_id=ids[1])
    engine().dispose()
    assert client.get(links[0]).status_code==404
    assert len(_ok(client.get(target))['matches'])==1
    _change(client,path,'label',label='clear',frame_id=ids[1])
    assert client.get(links[0]).status_code==404
    assert len(_ok(client.get(target))['matches'])==2
    assert client.get(links[1]).content==photos[0]
    if not real:
        sample_overlap(wid,photos[0])
        assert len(_ok(client.get(target))['matches'])==1
        assert client.get(links[1]).status_code==404
    _ok(change('stop'))
    assert client.get(links[1]).status_code==409
    _ok(change('start'))
    assert client.get(links[1]).status_code==409


def test_clear_history_requires_live_access_and_current_review(clock,station,client,account,monkeypatch):
    exercise(station,client,account,monkeypatch,clock,[jpeg(scene(i)) for i in range(3)])


@pytest.mark.skipif(not os.getenv('GA_SDIS_ORIGINALS'),reason='Requires opened Pyro-SDIS stills and real detector runtime')
def test_sdis_same_position_across_days(clock,client,account,monkeypatch):
    root = Path(os.environ['GA_SDIS_ORIGINALS'])
    photos = [(root/f'force-06_valbonne-67_2023-10-{time}.jpg').read_bytes()
              for time in ('16T08-47-33','17T07-23-54','18T09-55-32')]
    assert tuple(sha256(p).hexdigest() for p in photos)==KEYS
    for active in _station(client,account):
        exercise(active,client,account,monkeypatch,clock,photos,real=True)


@pytest.fixture()
def week(clock,monkeypatch):
    monkeypatch.setattr(settings(),'session_hours',240)
    clock.offset = -602525
    return clock


@pytest.mark.skipif(not os.getenv('GA_SDIS_CURRENT'),reason='Requires the opened public same-view sequence')
def test_same_site_replay(week,client,account,monkeypatch):
    root = Path(os.environ['GA_SDIS_ORIGINALS'])
    photos = [(root/f'force-06_valbonne-67_2023-10-{time}.jpg').read_bytes()
              for time in ('16T08-47-33','17T07-23-54')]
    photos.append(Path(os.environ['GA_SDIS_CURRENT']).read_bytes())
    assert tuple(sha256(p).hexdigest() for p in photos)==KEYS[:2]+(
        'c26c0b86b562ba4ff2d6c4600421a717e0c0d044e7fd6f0e1c74d4e4eba2cb20',)
    for active in _station(client,account):
        exercise(active,client,account,monkeypatch,week,photos,real=True,new_smoke=True)


def test_opposite_history(week,station,client,account,monkeypatch):
    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    photos = [jpeg(scene(i)) for i in range(4)]
    def infer(*args):
        return [dict(smoke_probability=.3,secondary_score=.81,box=BOX,secondary_box=BOX,
                     follow_up=False,support_count=1,alarm=False,visibility='detail',category='weak',
                     reason='烟雾疑点')]
    monkeypatch.setattr(worker,'infer',infer)
    for i,raw in enumerate(photos):
        week.offset = (i-3)*86400
        monkeypatch.setattr(worker,'capture',lambda *args:[(models.now(),raw)])
        assert worker.watch_once(wid)
        process(wid)
        item, = _ok(client.get(path+'?view=hints'))['frames']
        if i==0:
            first = item['id']
        if i<3:
            _change(client,path,'hint_label',label='clear',frame_id=item['id'])
    history = path+'/hint/'+item['id']+'/history'
    def images():
        result = _ok(client.get(history))
        return [(row['label'],history+'/'+row['image']) for row in result['matches']]
    before = images()
    assert [client.get(link).content for _,link in before]==photos[2:0:-1]
    for region in ({},{'region':[.12,.11,.24,.22]}):
        _change(client,path,'hint_label',label='smoke',frame_id=first,**region)
        assert images()==before
    _change(client,path,'hint_label',label='smoke',frame_id=first,region=BOX)
    engine().dispose()
    recent,opposite = images()
    assert recent==before[0] and opposite[0]=='smoke'
    assert client.get(opposite[1]).content==photos[0]
    assert current.staff.get(opposite[1]).status_code==403
    assert client.get(before[1][1]).status_code==404
    if os.getenv('GA_HISTORY_MIXED'):
        browser(station,monkeypatch,account,sha256(photos[3]).hexdigest(),
                [sha256(photos[i]).hexdigest() for i in (2,0)],BOX)
    with Session(engine()) as db,db.begin():
        record = db.get(FireFrame,first)
        record.data = dict(record.data,region=[.45,.4,.54,.51])
    assert client.get(opposite[1]).status_code==404
    assert images()==before and _ok(client.get(history))['limited']


def _reopen_history():
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host=='127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}',db.database)
    from generic_agents.api import app
    (user,password,wid),path,previous,expected = json.load(sys.stdin)
    with TestClient(app) as client:
        assert client.post('/api/login',json=dict(username=user,password=password)).status_code==200
        client.headers.update({'X-Workspace-ID':wid})
        result = _ok(client.get(path))
        if expected is None:
            assert result==dict(matches=[],limited=False)
            assert client.get(previous).status_code==404
        else:
            row, = result['matches']
            assert path+'/'+row['image']==previous
            response = client.get(previous)
            assert response.status_code==200 and sha256(response.content).hexdigest()==expected


@pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK')!='1',reason='Needs isolated database and independent API')
def test_reviewed_hint_persists_and_correction_withdraws_original(clock,client,account,monkeypatch):
    def infer(*args):
        return [dict(smoke_probability=.3,secondary_score=.81,box=BOX,secondary_box=BOX,
                     follow_up=False,support_count=1,alarm=False,visibility='detail',category='weak',
                     reason='烟雾疑点')]

    def reopen(expected):
        subprocess.run([sys.executable,'-B','-m','tests.test_fire_hint_history'],
                       env={**os.environ,'GA_STORAGE_DIR':str(settings().storage_dir)},
                       input=json.dumps([account,target,link,expected]),text=True,check=True,timeout=45)

    monkeypatch.setattr(worker,'infer',infer)
    for wid,url,current,_,_ in _station(client,account):
        path = _endpoint(url,current)
        for index in range(2):
            clock.offset = -95498 if index==0 else 0
            raw = jpeg(scene(index))
            monkeypatch.setattr(worker,'capture',lambda *args:[(models.now(),raw)])
            assert worker.watch_once(wid)
            process(wid)
            item, = _ok(client.get(path+'?view=hints'))['frames']
            target = path+'/hint/'+item['id']+'/history'
            if not index:
                assert _ok(client.get(target))==dict(matches=[],limited=False)
                old = item['id']
                _change(client,path,'hint_label',label='clear',frame_id=old)
        match, = _ok(client.get(target))['matches']
        link = target+'/'+match['image']
        engine().dispose()
        reopen(sha256(jpeg(scene(0))).hexdigest())
        _change(client,path,'hint_label',label='uncertain',frame_id=old)
        engine().dispose()
        reopen(None)
        assert _ok(client.get(url+'/alerts'))['total']==0


if __name__=='__main__':
    _reopen_history()
