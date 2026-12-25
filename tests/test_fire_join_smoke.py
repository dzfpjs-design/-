"""Start inside a verified, already opened recording. No playback wraps or field actions."""
from datetime import timedelta
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture, UNKNOWN
from generic_agents.fire_review import FireFrame
from generic_agents.models import Audit
from tests.test_fire_continuous_watch import start
from tests.test_fire_dispatch_browser import isolated
from tests.test_fire_parallel_review import fail
from tests.test_fire_repeat_recordings import material
from tests.test_fire_review import _endpoint
from tests.test_industry_video import _station, process
from tests.test_setup_trial import _ok


def joined(name):
    # Pinned ordinal positions from the beginning of one connected RTSP read.
    # No pre-roll, no prior detector context. Only the post-join sample times survive.
    folder, rows, unit = material(name,original=name=='neg02')
    if name=='neg02':
        # One documented false peak in a no-smoke original. Use first burst only.
        start, step = 347, ceil(.25/unit)
        indices = [start+i*step for i in range(5)]
    else:
        start, next_frame, step = (85,106,8) if name == 'pos13' else (70,87,7)
        indices = [start, *range(next_frame, len(rows), step)]
    frames = []
    for i in indices:
        raw = (folder/f'{i:06d}.jpg').read_bytes()
        assert sha256(raw).hexdigest() == rows[i]['jpeg']
        frames.append((i, round(1000000*(i-start)*unit), raw, rows[i]))
    return frames


def replay(client, live, monkeypatch, name, untimed):
    wid, current, _ = start(client, live)
    source = joined(name)
    originals = {i:raw for i, _, raw, _ in source}
    originals_by_number = {n:i for n,(i,_,_,_) in enumerate(source,1)}
    url = live[1]
    scored = []
    submit_original = video._post

    def receive(db, principal, watch, grant, app, batch, results, *args, **kwargs):
        submit_original(db, principal, watch, grant, app, batch, results, *args, **kwargs)
        for (_,n), r in zip(batch.media,results,strict=True):
            scored.append(dict(frame=originals_by_number[n], primary=r['smoke_probability'],
                               secondary=r['secondary_score'], category=r['category'],
                               check=r.get('view_check'), visible=r.get('visibility'),
                               issue=r.get('observation_issue'), alarm=r['alarm']))

    def capture(gateway, channel, deadline, permit, submit, **kwargs):
        base, started = permit.stamp(), time.monotonic()
        for first in range(0,len(source),5):
            batch = Capture()
            for n, (_,offset,raw,_) in enumerate(source[first:first+5], first+1):
                at = base + timedelta(microseconds=offset)
                batch.append((at,raw))
                batch.media.append((UNKNOWN if untimed and n==1 else offset+1,n))
                batch.deliveries.append(at)
            time.sleep(max(0,started+offset/1000000-time.monotonic()))
            permit()
            submit(batch)

    monkeypatch.setattr(video,'read_segment',capture)
    monkeypatch.setattr(video,'_post',receive)
    monkeypatch.setattr(video,'_blocked',fail)
    assert video.watch_once(wid)
    process(wid)
    engine().dispose()
    assert not current()['issue']
    assert len(scored) == len(source)
    for s,(i,_,_,row) in zip(scored,source,strict=True):
        assert s['frame']==i and not s['alarm']
        assert all(abs(s[k]-row[k])<.0001 for k in ('primary','secondary'))
    assert _ok(client.get(url+'/alerts'))['total'] == 0
    path = _endpoint(url, current)
    page = _ok(client.get(path+'?view=hints'))
    pending = page['frames']
    photos = []
    with Session(engine()) as db:
        for item in pending:
            f = db.get(FireFrame,item['id'])
            record = db.scalars(select(Audit).filter_by(workspace_id=wid,object_id=f.signal,
                                                        action='industry.video.frame')).one().data
            n = record['media_clock']['ordinal']
            i = originals_by_number[n]
            route = path+'/hint/'+item['id']
            assert current.staff.get(route).status_code == 403
            assert client.get(route).content == originals[i]
            photos.append(dict(frame=i, fields=sorted(item), label=item['label']))
    with (Path(os.environ['GA_FIRE_JOIN'])/(name+('-untimed' if untimed else '')+'.json')).open('x') as out:
        json.dump(dict(samples=scored, photos=photos, alarms=0, acceptance=False),out,allow_nan=False)
    assert current()['pending_hints'] == page['hints'] == len(photos) == 1
    assert photos[0]['frame'] == {'pos13':85,'neg07':94,'neg02':347}[name]
    assert photos[0]['label'] is None
    return current, path, pending[0], originals[photos[0]['frame']]


@pytest.mark.skipif(not os.getenv("GA_FIRE_JOIN"),reason="Requires authorized FIRESENSE scores and images")
@pytest.mark.parametrize('name,untimed',[('pos13',False),('pos13',True),('neg07',False),
                                          ('neg02',False),('neg02',True)])
def test_first_exposure_after_join(client,account,monkeypatch,name,untimed):
    isolated()
    for live in _station(client,account):
        current,path,item,raw = replay(client,live,monkeypatch,name,untimed)
        # A single untimed pedestrian shot still merits inspection under the two-model rule.
        # Count the false cue, never credit it as a smoke detection.
        assert bool(item.get('wide_hint')) == (name=='pos13' or name=='neg02' and untimed)
        board = _ok(client.get(path+'/hints/board'))['frames']
        assert board[0].get('wide_hint') == item.get('wide_hint')
        if not item.get('wide_hint'):
            assert not current().get('wide_hint')
            continue
        expected = dict(count=1) if untimed else dict(count=3, interval_ms=1235)
        assert item['wide_hint'] == expected
        assert current()['wide_hint'] == dict(id=item['id'],position=0,at=item['at'],count=expected['count'])
        if name=='neg02':
            from tests.test_fire_review import _change
            _change(client,path,'hint_label',frame_id=item['id'],label='clear')
            engine().dispose()
            assert not current().get('wide_hint')
            done, = _ok(client.get(path+'?view=examined'))['frames']
            assert done['id']==item['id'] and done['label']=='clear'
            assert not _ok(client.get(live[1]+'/alerts'))['total']
            continue
        if os.getenv('GA_FIRE_JOIN_DESK'):
            review_original(live, account, path, item['id'], sha256(raw).hexdigest(), monkeypatch, untimed)
            engine().dispose()
            assert not current().get('wide_hint') and not current()['pending_hints']
            assert _ok(client.get(live[1]+'/alerts'))['total']==0


def review_original(live, account, path, identity, checksum, monkeypatch, untimed):
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    folder = Path(os.environ['GA_FIRE_JOIN_DESK'])/('single' if untimed else 'timed')
    folder.mkdir(parents=True,exist_ok=True)
    server = uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning',access_log=False))
    thread = threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        for _ in range(120):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
        monkeypatch.setattr(settings(),'allowed_origins',site)
        desk = f"{site}/setup/?view=industry&instance={live[1].split('/')[-1]}&workspace={live[0]}"
        args = [desk,account[0],account[1],identity,checksum,str(folder),untimed]
        subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],str(Path(__file__).with_name('fire_join_browser.py'))],
                       input=json.dumps(args),text=True,check=True,timeout=65)
    finally:
        server.should_exit = True
        thread.join(5)
    subprocess.run([sys.executable,'-m','tests.test_fire_review_cue_browser','--reopen'],
                   env={**os.environ,'GA_STORAGE_DIR':str(settings().storage_dir)},
                   input=json.dumps([account,path,identity,None,checksum]),text=True,check=True,timeout=35)
