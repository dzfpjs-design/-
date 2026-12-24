"""Checks run on isolated PostgreSQL, without contacting a field device."""
from hashlib import sha256
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_detail_review as detail, fire_frame_detail as decoder
from generic_agents import industry_video_worker as worker, industry_video_inference as inference
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame, FireBook
from generic_agents.models import Observation
from tests import test_industry_video
from tests.test_fire_continuous_watch import picture, start
from tests.test_fire_parallel_review import AREA, fail, one, weak
from tests.test_fire_review import _endpoint, _change
from tests.test_industry_video import process
from tests.test_setup_trial import _ok

station = test_industry_video.station
FORMATS = [False, pytest.param(True, marks=pytest.mark.skipif(
    not (os.getenv('GA_DETAIL_PAIR') and os.getenv('GA_DETAIL_RGB_FRAME')),
    reason='Requires the verified FIRESENSE exposure'))]


@pytest.fixture
def pair_station(client, account, request, lossless):
    if lossless:
        yield from test_industry_video._station(client, account)
    else:
        yield request.getfixturevalue('station')


def seed_detail(client, station, monkeypatch, *, real=False, linked=False, reject=None, lossless=False):
    wid, current, _ = start(client, station)
    endpoint = _endpoint(station[1], current)
    if real:
        directory = Path(os.environ['GA_WIRE_ORIGINAL'])/'pos03'/'relay'
        earlier = (directory/'000168.jpg').read_bytes()
        standard = (directory/'000172.jpg').read_bytes()
        high = (Path(os.environ['GA_WIRE_DETAIL'])/'pos03'/'relay90'/'000172.jpg').read_bytes()
        assert sha256(standard).hexdigest() == '9184b1d180aaadb3467061f99543d4b6bad958503f45e81411a9177c0d083eda'
        assert sha256(high).hexdigest() == '1de96bed9ac6df37f57e5829885862cc6e09b3d84a3bfeefce4283369c953437'
        if lossless:
            from uuid import UUID
            from generic_agents.config import settings
            monkeypatch.setattr(settings(), 'video_watch_detail_workspace', UUID(str(wid)))
            monkeypatch.setattr(settings(), 'video_watch_detail_lossless', True)
            high = Path(os.environ['GA_DETAIL_RGB_FRAME']).read_bytes()
            assert sha256(high).hexdigest() == '8e8c0e09643f96fc190ad19eb2f408588702216a25a92399edf3300b37abf9b4'
            # zlib versions need not produce identical PNG bytes. Pin the decoder
            # fixture, then compute the exact container produced by this test worker.
            from PIL import Image
            from io import BytesIO
            with Image.open(BytesIO(high)) as rgb:
                encoded = BytesIO()
                rgb.save(encoded, format="PNG", compress_level=6)
                high = encoded.getvalue()
                with Image.open(BytesIO(high)) as decoded:
                    assert decoded.tobytes() == rgb.tobytes()
    else:
        earlier, standard, high = (picture(c)[0][1] for c in ('blue','red','pink'))

        def infer(batch, *args):
            rows = weak(batch)
            if batch[0][1] == standard:
                rows[0]['smoke_probability'] = .47
            return rows

        monkeypatch.setattr(worker, 'infer', infer)
        monkeypatch.setattr(inference, 'inspect_detail', lambda *args:dict(
            primary=.55, box=[0,0,1,1] if reject == 'large' else AREA))

    if reject == 'blind':
        from tests.test_fire_sampling import _sample
        _sample(client, endpoint)
    if reject == 'duplicate':
        from generic_agents.models import Audit
        from generic_agents.industry_video import IndustryVideoWatch as Watch
        with Session(engine()) as db, db.begin():
            owner = db.scalar(select(Watch.actor_id).filter_by(workspace_id=wid))
            db.add(Audit(workspace_id=wid, actor_id=owner, action=worker._ACTION,
                         object_id=str(uuid4()), data={'sha':sha256(standard).hexdigest()}))
    offered, errors = [], []
    submit_offer = decoder.Inspector.offer
    original = detail.prepare

    def prepare(*args):
        callback = original(*args)

        def record(*payload):
            try:
                return callback(*payload)
            except Exception as exc:
                errors.append(exc)
                raise
        return record

    def offer(self, *args, **kwargs):
        future = submit_offer(self, *args, **kwargs)
        if future:
            offered.append(future)
        return future

    def fetch(stream, identity):
        assert identity == decoder.key(266667, 5, standard)
        return picture('white')[0][1][:16] if reject == 'damaged' else high

    def read(g, c, d, permit, submit, *, quality):
        permit()
        if not linked:
            submit(one(earlier))
        batch = one(standard)
        batch.media = [(266667, 5)]
        if lossless:
            from io import BytesIO
            import time
            from PIL import Image
            assert quality.inspector.lossless
            holder = decoder.start_child(quality.inspector.child.dup().detach(), d)
            with Image.open(BytesIO(high)) as image:
                # Source RGB came from the H.264 relay, before JPEG compression.
                check = BytesIO()
                image.save(check, format="JPEG", quality=72, optimize=False)
                assert check.getvalue() == standard
                holder.put(time.monotonic(), decoder.key(266667, 5, standard), image.copy())
        submit(batch)
        assert len(offered) == 1
        offered[0].result(timeout=20)
        if reject == 'damaged':
            assert errors and isinstance(errors[0], OSError)
            assert quality.counts['unavailable'] == 1
        elif errors:
            raise errors[0]
        assert quality.counts.get('reviewed_pairs',0) == int(not reject), quality.counts
        if lossless:
            assert quality.counts['lossless'] == 1 and not quality.counts['lossless_fallback']

    monkeypatch.setattr(worker, 'read_segment', read)
    monkeypatch.setattr(worker, '_blocked', fail)
    monkeypatch.setattr(detail, 'prepare', prepare)
    if not lossless:
        monkeypatch.setattr(decoder, 'fetch', fetch)
    monkeypatch.setattr(decoder.Inspector, 'offer', offer)
    if lossless:
        assert worker.watch_once(str(wid))
    else:
        assert worker.watch_once(wid, picture_mode='same', review_details=True)
    process(wid)
    engine().dispose()
    assert _ok(client.get(station[1]+'/alerts'))['total'] == 0
    with Session(engine()) as db:
        assert len(db.scalars(select(Observation)).all()) == 1
        frame, = db.scalars(select(FireFrame)).all()
        assert frame.data['sha'] == sha256(standard if linked else earlier).hexdigest()
    return wid, current, endpoint, standard, high


@pytest.mark.parametrize('reject', ['blind', 'duplicate', 'damaged'])
def test_protected_exposure_and_bad_image_do_not_enter_review(client, station, monkeypatch, reject):
    _, current, endpoint, _, _ = seed_detail(client, station, monkeypatch, reject=reject)
    assert not current()['pending_detail']
    assert not _ok(client.get(endpoint+'?view=detail'))['frames']
    with Session(engine()) as db:
        assert not db.scalar(select(detail.Detail))


@pytest.mark.parametrize('linked', [False, True])
@pytest.mark.parametrize('lossless', FORMATS)
def test_verified_pair_uses_original_queue_only_for_exact_exposure(client, pair_station, monkeypatch,
                                                                  linked, lossless):
    station = pair_station
    _, current, endpoint, standard, high = seed_detail(
        client, station, monkeypatch, linked=linked, real=lossless, lossless=lossless)
    assert current()['pending_detail'] == int(not linked)
    state = _ok(client.get(endpoint+'?view=hints'))
    hint, = state['frames']
    assert ('detail_id' in hint) == linked
    item = hint if linked else _ok(client.get(endpoint+'?view=detail'))['frames'][0]
    assert item.get('detail_lossless', False) is lossless
    assert 'region' not in item and item.get('review_cue')
    path = endpoint+'/detail/'+item['detail_id']
    for suffix, raw in [('',standard),('/high',high)]:
        assert current.staff.get(path+suffix).status_code == 403
        response = client.get(path+suffix)
        assert response.headers['content-type'] == ('image/png' if suffix and lossless else 'image/jpeg')
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert response.content == raw and 'no-store' in response.headers['cache-control']
    if linked:
        assert client.post(endpoint,json=dict(action='detail_label',frame_id=item['detail_id'],
            request_id=str(uuid4()),version=state['version'],label='clear')).status_code == 409
    _change(client, endpoint, 'hint_label' if linked else 'detail_label',
            frame_id=item['id'],label='smoke',region=[.3,.4,.6,.7])
    engine().dispose()
    reviewed, = _ok(client.get(endpoint+'?view='+('examined' if linked else 'detail_done')))['frames']
    assert reviewed['label']=='smoke' and reviewed['region']==[.3,.4,.6,.7]
    assert reviewed['detail_id']==item['detail_id'] and 'review_cue' not in reviewed
    assert reviewed.get('detail_lossless', False) is lossless
    assert current()['pending_detail']==0 and client.get(path+'/high').content==high
    with Session(engine()) as db:
        assert db.scalar(select(FireFrame)).label == ('smoke' if linked else None)
        if not linked:
            assert not db.scalar(select(FireBook))
    _ok(station[3]('stop'))
    assert client.get(path+'/high').status_code == 409

def test_unexpected_metadata_after_pixels_is_rejected():
    from io import BytesIO
    from struct import pack
    from zlib import crc32
    from PIL import Image
    output = BytesIO()
    Image.new("RGB", (32, 16)).save(output, format="PNG")
    plain = output.getvalue()
    assert detail._size(plain, lossless=True) == (32, 16)
    chunk = b"tEXtcomment\0unwanted"
    amended = plain[:-12] + pack(">I", len(chunk)-4) + chunk + pack(">I", crc32(chunk)) + plain[-12:]
    with pytest.raises(ValueError):
        detail._size(amended, lossless=True)


def test_correct_decision_after_sampling_does_not_lose_or_reuse_a_photo(client, station, monkeypatch):
    from generic_agents.fire_sampling import collect, SpotFrame
    from generic_agents.industry_video import IndustryVideoWatch as Watch
    from tests.test_fire_sampling import _sample
    _, current, endpoint, standard, high = seed_detail(client, station, monkeypatch)
    frame, = _ok(client.get(endpoint+'?view=detail'))['frames']
    path = endpoint+'/detail/'+frame['id']
    _sample(client, endpoint)
    assert current()['pending_detail']==1 and client.get(path+'/high').content==high
    with Session(engine()) as db, db.begin():
        row = db.scalar(select(Watch))
        batch = one(standard)
        collect(db,row,None,batch,weak(batch))
        assert not db.scalar(select(SpotFrame))
    _change(client, endpoint, 'detail_label', frame_id=frame['id'], label='smoke',region=AREA)
    _sample(client, endpoint, False)
    assert client.get(path).content==standard
    state = _ok(client.get(endpoint+'?view=detail_done'))
    first, = state['frames']
    assert first['detail_version']==2 and first['region']==AREA
    _change(client, endpoint, 'detail_label', frame_id=frame['id'], label='clear', detail_version=2)
    engine().dispose()
    corrected, = _ok(client.get(endpoint+'?view=detail_done'))['frames']
    assert corrected['detail_version']==3 and corrected['label']=='clear' and 'region' not in corrected
    with Session(engine()) as db, db.begin():
        pair = db.get(detail.Detail,frame['id'])
        pair.label = 'smoke'
    assert client.get(path).status_code==409


@pytest.mark.parametrize('lossless', FORMATS)
def test_damaged_pair_blocks_decision_and_can_be_recovered(client, pair_station, monkeypatch, lossless):
    station = pair_station
    _, current, endpoint, standard, high = seed_detail(
        client, station, monkeypatch, real=lossless, lossless=lossless)
    frame, = _ok(client.get(endpoint+'?view=detail'))['frames']
    path = endpoint+'/detail/'+frame['id']
    with Session(engine()) as db, db.begin():
        db.get(detail.Detail,frame['id']).high = high[:-1] if lossless else standard
    assert client.get(path).status_code==409
    assert client.get(path+'/high').status_code==409
    assert client.post(endpoint,json=dict(action='detail_label',frame_id=frame['id'],label='smoke',
        request_id=str(uuid4()),version=0)).status_code==409
    with Session(engine()) as db, db.begin():
        pair = db.get(detail.Detail,frame['id'])
        assert pair.label is None
        pair.high = high
    assert client.get(path).content==standard and current()['pending_detail']==1
    _change(client, endpoint, 'detail_label',frame_id=frame['id'],label='uncertain')


@pytest.mark.parametrize('size,allowed', [(.38,True),(.40,False),(.75,False)])
def test_both_windows_must_be_localized(size, allowed):
    box = [0,0,size,size]
    assert detail._compact(dict(primary=.48,box=box),dict(primary=.52,box=box)) == allowed
    close = [0,0,.38,.38]
    broad = [0,0,.40,.40]
    assert not detail._compact(dict(primary=.48,box=close),dict(primary=.52,box=broad))
    assert not detail._compact(dict(primary=.48,box=broad),dict(primary=.52,box=close))

def test_high_recheck_cannot_delay_or_duplicate_new_primary_alarm(client, station, monkeypatch):
    from threading import Event
    from uuid import UUID
    from generic_agents.config import settings
    wid, current, _ = start(client, station)
    monkeypatch.setattr(settings(), 'video_watch_detail_workspace', UUID(wid))
    started, release = Event(), Event()
    standard, high, urgent = (picture(c)[0][1] for c in ('blue','pink','red'))
    futures = []
    original_offer = decoder.Inspector.offer

    def track(*args, **kwargs):
        if future := original_offer(*args, **kwargs):
            futures.append(future)

    def held(*args):
        started.set()
        if not release.wait(15):
            raise TimeoutError
        return dict(primary=.55, box=AREA)

    def infer(batch, *args):
        if batch[0][1] == urgent:
            return [dict(smoke_probability=.83, secondary_score=.84, box=AREA, secondary_box=AREA,
                         alarm=True, follow_up=True, category="broad", reason="烟雾核查")]
        return [dict(weak(batch)[0],smoke_probability=.47)]

    def read(g, c, d, permit, submit, *, quality):
        try:
            submit(one(standard))
            assert started.wait(5)
            process(wid)
            permit()
            next_frame = one(urgent)
            next_frame.media = [(250000, 2)]
            submit(next_frame)
            process(wid)
            assert current()['latest']['alarm'] and _ok(client.get(station[1]+'/alerts'))['total'] == 1
            assert len(futures) == 1 and not futures[0].done()
        finally:
            release.set()
        futures[0].result(timeout=5)
        assert quality.counts['supported']==1 and not quality.counts.get('reviewed_pairs')

    monkeypatch.setattr(worker,'read_segment',read)
    monkeypatch.setattr(worker,'_blocked',fail)
    monkeypatch.setattr(worker,'infer',infer)
    monkeypatch.setattr(inference,'inspect_detail',held)
    monkeypatch.setattr(decoder,'fetch',lambda *args:high)
    monkeypatch.setattr(decoder.Inspector,'offer',track)
    assert worker.watch_once(wid)
    with Session(engine()) as db:
        assert not db.scalar(select(detail.Detail))
        assert len(db.scalars(select(Observation)).all())==2
