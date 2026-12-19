"""Two days of private fixed-camera stills. Replay in a disposable database only."""
from collections import Counter
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from time import monotonic

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from generic_agents import media_monitor, models, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch
from tests.test_fire_hint_priority import _raise_blocked
from tests.test_fire_review import _endpoint
from tests.test_industry_video import process, _station
from tests.test_setup_trial import _ok

ARCHIVES = {
    '20261203':'e930f32f58284c0019eeb429fbdcf961e6df57d7881c102bc2e5373e641179c7',
    '20261204':'afe540134cc815853e3a2676d64d5559683f1cb6b6e202bc082f5f34ff54ffc9',
}


def records(root):
    previous = None
    for day, digest in ARCHIVES.items():
        data = (root/day/'rows.json').read_bytes()
        assert sha256(data).hexdigest()==digest
        items = json.loads(data)
        assert len(items)==1440
        for index,item in enumerate(items):
            assert item['index']==index and item['day']==day
            assert previous is None or 58<=item['stamp']-previous<=62
            previous = item['stamp']
            assert item['file']==f'{day}/{index:04d}.jpg'
            assert item['row']['alarm'] == (item['row']['smoke_probability']>=.50)
            yield item


@pytest.mark.skipif(not os.getenv('GA_FIRE_48H_QUEUE'),reason='Private camera scores and disposable PG')
def test_full_two_day_hint_workload(client, account, monkeypatch, tmp_path):
    root = Path(os.environ['GA_FIRE_DAY_REPLAY'])
    _replay(root,client,account,monkeypatch,tmp_path)


@pytest.mark.skipif(os.getenv('GA_FIRE_DAY_BOARD')!='1',reason='Private retained photos and disposable PG')
def test_retained_board(client, account, monkeypatch, tmp_path):
    """Revisit the full replay's retained photos only. No alert-rate inference here."""
    root = Path(os.environ['GA_FIRE_DAY_REPLAY'])
    hints = _baseline(root)['hints']
    _replay(root,client,account,monkeypatch,tmp_path,retained=hints)


def _baseline(root):
    data = (root.parent/'值守入库.json').read_bytes()
    assert sha256(data).hexdigest()=='47f5ccc056f840191477be7f7f46e81299ecefa4caddc4f5765c09e2e5debc4f'
    baseline = json.loads(data)
    assert baseline['archives']==ARCHIVES and baseline['frames']==2880
    hints = baseline['hints']
    assert len(hints)==66 and hints==sorted(set(hints),reverse=True)
    return baseline


def _check_board(client, path, photos, retained, added=0):
    params = {}
    counts = Counter()
    seen = []
    for offset in range(0,len(retained),4):
        page = _ok(client.get(path+'/hints/board',params=params))
        frames = page['frames']
        assert page['hints']==len(retained) and page['newer']==offset
        assert [photos[f['id']] for f in frames]==retained[offset:offset+4]
        assert all(f['label'] is None and not f.get('unavailable') for f in frames)
        seen.extend(f['id'] for f in frames)
        assert page['older']==len(retained)-len(seen)
        counts.update(f['condition'] for f in frames)
        params = {'older':frames[-1]['id']}
    assert len(set(seen))==len(seen)==66+added
    assert counts=={'limited':31,'wide':19,'local':16+added}


def _replay(root,client,account,monkeypatch,tmp_path,retained=None):
    rows = list(records(root))
    assert len(rows)==2880 and len({r['source_sha'] for r in rows})==len(rows)
    indices = range(len(rows)) if retained is None else sorted(retained)
    started = monotonic()

    class Clock(datetime):
        stamp = models.now()

        @classmethod
        def now(cls,tz=None):
            return cls.stamp.astimezone(tz) if tz else cls.stamp.astimezone().replace(tzinfo=None)

    def capture(gw, channel, permit, duration):
        permit()
        return [(models.now(),jpeg)]

    def infer(batch, context, pins, validate):
        validate()
        assert batch==[(models.now(),jpeg)] and context['threshold']==.50
        return [dict(sample['row'])]

    for active in _station(client,account):
        wid, url, current, change, _ = active
        path = _endpoint(url,current)
        origin = models.now()+timedelta(seconds=2)
        pending = {}
        with monkeypatch.context() as patch:
            patch.setattr(models,'datetime',Clock)
            patch.setattr(media_monitor,'clock',lambda db:models.now())
            patch.setattr(worker,'capture',capture)
            patch.setattr(worker,'infer',infer)
            patch.setattr(worker,'_blocked',_raise_blocked)
            for step,i in enumerate(indices,1):
                sample = rows[i]
                Clock.stamp = origin+timedelta(seconds=sample['stamp']-rows[0]['stamp'])
                jpeg = (root/sample['file']).read_bytes()
                assert sha256(jpeg).hexdigest()==sample['jpeg']
                assert worker.watch_once(wid)
                with Session(engine()) as db:
                    watch=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
                    latest=watch.data['latest']
                    assert datetime.fromisoformat(latest['at'])==Clock.stamp
                    assert not watch.data['issue'] and latest['alarm']==sample['row']['alarm']
                if signal:=latest.get('signal'):
                    assert signal not in pending
                    pending[signal]=i
                    with Session(engine()) as db,db.begin():
                        db.execute(update(models.Job).filter_by(workspace_id=wid,kind='process_observation',
                            status='queued').values(available_at=func.clock_timestamp()))
                    process(wid)
                if step in (1,12) or step%120==0:
                    progress=dict(frames=step,signals=len(pending),seconds=round(monotonic()-started,2))
                    (tmp_path/'progress.json').write_text(json.dumps(progress))
                    print(progress,flush=True)
        engine().dispose()
        with Session(engine()) as db:
            reads=db.scalar(select(func.count()).select_from(models.VideoReadReservation).filter_by(workspace_id=wid))
            assert reads==len(indices)
            photos={f.id:pending[f.signal] for f in db.scalars(select(FireFrame).filter_by(workspace_id=wid))}
            alarms=[pending[f.signal_id] for f in db.scalars(select(IndustryAlarm).filter_by(workspace_id=wid))]
            assert all(rows[i]['row']['alarm'] for i in alarms)
        n = current()['pending_hints']
        hints = []
        for offset in range(0,max(1,n),20):
            page = _ok(client.get(path,params={'view':'hints','offset':offset}))
            assert page['hints']==n
            for frame in page['frames']:
                i = photos[frame['id']]
                assert not rows[i]['row']['alarm']
                assert frame['label'] is None
                image = client.get(path+'/hint/'+frame['id'])
                assert image.status_code==200 and sha256(image.content).hexdigest()==rows[i]['jpeg']
                hints.append(i)
        assert len(hints)==n and sorted(set(hints),reverse=True)==hints
        if retained is not None:
            assert hints==retained and not alarms
            _check_board(client,path,photos,retained)
        else:
            baseline = _baseline(root)
            assert sorted(alarms)==baseline['alarms']
            assert hints==sorted([*baseline['hints'],2121,2127],reverse=True)
            assert sorted(photos.values())==sorted([*baseline['originals'],2121,2127])
            _check_board(client,path,photos,hints,added=2)
        result=dict(archives=ARCHIVES,frames=reads,signals=list(pending.values()),
                    originals=sorted(photos.values()),alarms=sorted(alarms),hints=hints)
        (tmp_path/'queue.json').write_text(json.dumps(result,sort_keys=True))
        print('queue',reads,len(pending),len(alarms),n,flush=True)
        _ok(change('stop'))
