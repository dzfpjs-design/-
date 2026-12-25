"""Exercise competing weak photos on the real watch and read back the saved evidence."""
from datetime import timedelta
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_watch_focus import weak_detail
from generic_agents.models import now
from tests.test_fire_continuous_watch import start, picture
from tests.test_fire_hint_priority import _prediction, _hint_images, _raise_blocked
from tests.test_fire_review import _endpoint
from tests.test_industry_video import process, station
from tests.test_setup_trial import _ok

WIDE = [.1, .15, .75, .75]
SMALL = [.22, .32, .27, .41]
RECORD = '1476b2df3a10bcb5b90776375a85c4e277b4cb5584b6fe1ff0669ae72787f538'


def _wide():
    return _prediction(smoke_probability=.43, box=WIDE, secondary_score=.01)


def _local():
    return _prediction(smoke_probability=.04, secondary_score=.84, secondary_box=SMALL)


def test_detail_tiebreak_is_bounded_by_evidence_freshness_and_review_mode():
    batch = [(now(), b'wide'), (now(), b'detail')]
    seen = set()
    db = SimpleNamespace(scalars=lambda query:seen)
    person = SimpleNamespace(workspace_id='one')

    def chosen(other=None, requested=False, threshold=.5):
        return video._select_frame(db, person, batch, [_wide(), other or _local()],
                                   requested, threshold=threshold)

    assert chosen() == 1
    assert chosen(requested=True) == 0
    assert chosen(threshold=None) == 0
    assert chosen(threshold=.7) == 0
    assert chosen(dict(_local(), secondary_box=WIDE)) == 0
    assert chosen(dict(_local(), secondary_box=None)) == 0
    assert chosen(dict(_local(), visibility='limited')) == 0
    assert chosen(dict(_local(), view_changed=True)) == 0
    assert chosen(dict(_local(), signal_missing=True)) == 0
    assert chosen(dict(_local(), comparison_failed=True)) == 0
    assert chosen(dict(_local(), box=SMALL, secondary_score=.18, smoke_probability=.23)) == 1
    seen.add(sha256(b'detail').hexdigest())
    assert chosen() == 0
    # A real alarm or a corroborated follow-up still wins even if already seen.
    assert chosen(dict(_local(), alarm=True, smoke_probability=.77, category='alert')) == 1
    assert chosen(dict(_local(), follow_up=True, category='persistent')) == 1


@pytest.mark.parametrize('first', ['wide','limited','local'])
def test_one_clearer_photo_preserves_follow_up_and_alarm(client, station, monkeypatch, first):
    wid, current, _ = start(client, station)
    url = station[1]
    path = _endpoint(url, current)
    shots = [picture(color)[0][1] for color in ('blue','green','red','gold','orange','gray')]
    opening = {'wide':_wide(), 'limited':dict(_local(), visibility='limited'), 'local':_local()}[first]
    cases = [opening, _local(), _local(),
             dict(_local(), observation_issue='secondary_repeat', support_count=2),
             dict(_local(), category='persistent', follow_up=True, support_count=2, follow_up_box=SMALL),
             dict(_local(), category='alert', alarm=True, smoke_probability=.85, follow_up=True, follow_up_box=SMALL)]
    decisions = dict(zip(shots, cases, strict=True))
    expected = {0, 3, 4, 5} if first=='local' else {0, 1, 3, 4, 5}

    def stream(gateway, channel, duration, validate, submit):
        for i, image in enumerate(shots):
            validate()
            submit([(now(), image)])
            view = current()
            assert bool(view['latest'].get('signal')) == (i in expected)
            assert view['latest']['alarm'] == (i == 5)
            assert 'needs_detail' not in view['frame']
            if i == 1 and i in expected:
                assert view['frame']['focus'] == SMALL
                assert view['frame']['signal'] == view['latest']['signal']
    monkeypatch.setattr(video, '_blocked', _raise_blocked)
    monkeypatch.setattr(video, 'read_segment', stream)
    monkeypatch.setattr(video, 'infer', lambda batch,*args:[dict(decisions[data]) for _,data in batch])
    assert video.watch_once(wid)
    for _ in expected:
        process(wid)
    engine().dispose()
    assert _hint_images(client, path, current) == [shots[i] for i in sorted(expected-{5}, reverse=True)]
    assert _ok(client.get(url+'/alerts'))['total']==1


def _timed_burst(root):
    from scripts.fire_alert_video import checked
    from scripts.fire_timed_review import sample_times
    from scripts.fire_wire_probe import source
    folder = root/'网关逐帧复核/pos08/relay'
    meta, _, ticks = source(root/'FIRESENSE', 'pos08')
    record = json.loads(checked(folder/'result.json', RECORD))
    assert record['key'] == meta['sha256'] and [r['pts'] for r in record['rows']] == ticks
    samples = list(sample_times(ticks, Fraction(meta['time_base'])))[45:50]
    assert [n for n, _ in samples] == [180,184,188,192,196]
    return [(t-samples[0][1], checked(folder/f'{n:06d}.jpg', record['rows'][n]['jpeg'])) for n,t in samples]


@pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_TEMPORAL','GA_SMOKE_PYTHON',
                    'GA_PLAYWRIGHT_PYTHON','GA_VERIFY_RESIDENT')), reason='Private archive and local detectors')
def test_archived_burst_infers_retains_and_reviews_the_original(client, account, monkeypatch, tmp_path):
    from tests import test_fire_hint_browser as browser
    from tests.test_industry_video import _station
    shots = _timed_burst(Path(os.environ['GA_FIRE_TEMPORAL']))
    expected = sha256(shots[2][1]).hexdigest()
    for active in _station(client, account):
        wid, url, current, _, _ = active
        def capture(gateway, channel, permit, duration):
            start_at = monotonic()
            origin = now()
            batch = []
            for offset, raw in shots:
                sleep(max(0, start_at+offset-monotonic()))
                permit()
                batch.append((origin+timedelta(seconds=offset), raw))
            return batch

        monkeypatch.setattr(video, 'capture', capture)
        monkeypatch.setattr(video, '_blocked', _raise_blocked)
        assert video.watch_once(wid)
        process(wid)
        engine().dispose()
        view = current()
        latest = view['latest']
        assert latest['count']==5 and latest['score'] < .20 and not latest['alarm']
        assert view['frame']['signal']==latest['signal'] and view['pending_hints']==1
        with Session(engine()) as db:
            photo = db.scalars(select(FireFrame).filter_by(workspace_id=wid, signal=latest['signal'])).one()
            assert photo.data['sha']==expected and photo.data['features']['secondary_score'] >= .5
            box = photo.data['features']['secondary_box']
            assert box==photo.data['focus']['box']==view['frame']['focus']
            identity = photo.id
        path = _endpoint(url, current)
        browser._reopen_review(account, path, identity, box, expected)
        with browser._workbench(active, monkeypatch) as desk:
            payload=[desk, account[0], account[1], [expected], latest['reason'], str(tmp_path),
                     box, len(shots), True, None]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], browser.__file__],
                           text=True, input=json.dumps(payload), check=True, timeout=60)
        engine().dispose()
        browser._reopen_review(account, path, identity, None, expected)
        with Session(engine()) as db:
            saved = db.get(FireFrame, identity)
            assert saved.label=='smoke' and not saved.data.get('region')
        assert current()['pending_hints']==0 and _ok(client.get(url+'/alerts'))['total']==0


@pytest.mark.parametrize('variation',['different','overlap','pan','contrast','reviewed'])
def test_later_secondary_position_has_one_slot_and_does_not_suppress_an_alarm(client,station,monkeypatch,variation):
    """Accelerate only the scheduler, with synthetic weak predictions and an actual database."""
    from io import BytesIO
    from PIL import Image,ImageDraw
    from generic_agents import industry_video_worker as worker
    from generic_agents.models import now
    from tests.test_fire_review import _change

    wid,url,current,_,_ = station
    path = _endpoint(url,current)
    first_box = [.02,.04,.08,.12]
    previous = _prediction(smoke_probability=.34,secondary_score=.1,box=first_box,
                           secondary_box=first_box,observation_issue='single_frame',support_count=0)
    new = dict(_local(),support_count=0,observation_issue='single_frame')
    if variation=='overlap':
        new['secondary_box'] = first_box
    another = dict(new,secondary_box=[.57,.55,.63,.6])
    alarm = dict(another,category='alert',smoke_probability=.87,box=SMALL,follow_up_box=SMALL,
                 alarm=True,follow_up=True,observation_issue=None)
    shots = []
    for i in range(4):
        frame = Image.new('RGB',(320,180),'white')
        paint = ImageDraw.Draw(frame)
        paint.rectangle([0,0,65 if i and variation=='pan' else 170,179],fill='navy')
        size = 8 if variation=='contrast' else 4
        paint.rectangle([195+10*i,10,195+size+10*i,10+size],fill='red')
        data = BytesIO()
        frame.save(data,format='JPEG')
        shots.append(data.getvalue())
    incoming = iter(shots)
    answers = iter([previous,new,another,alarm])
    monkeypatch.setattr(worker,'_blocked',_raise_blocked)
    monkeypatch.setattr(worker,'capture',lambda *args:[(now(),next(incoming))])
    monkeypatch.setattr(worker,'infer',lambda *args:[dict(next(answers))])
    assert worker.watch_once(wid)
    process(wid)
    original = current()['latest']['signal']
    if variation=='reviewed':
        f, = _ok(client.get(path+'?view=hints'))['frames']
        _change(client,path,'hint_label',frame_id=f['id'],label='clear')
    sleep(2.05)
    # A repeated region spends no slot. The third photo can still show a new one.
    extra = {'different':1,'overlap':2}.get(variation)
    for i in range(1,4):
        with Session(engine()) as db,db.begin():
            row = db.scalars(select(worker.Watch).filter_by(workspace_id=wid)).one()
            assert row.data['sent']['signal']==original
            row.due = now()-timedelta(seconds=1)
        assert worker.watch_once(wid)
        expected = i==3 or i==extra
        assert bool(current()['latest'].get('signal'))==expected, (variation,i)
        if expected:
            process(wid)
    assert _ok(client.get(url+'/alerts'))['total']==1
    expected = [] if variation=='reviewed' else [shots[0]]
    if extra:
        expected.insert(0,shots[extra])
    assert _hint_images(client,path,current)==expected
