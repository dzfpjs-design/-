"""Independent camera leases, receipts and evidence in a single real test workspace."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from threading import Event
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit, MediaChannel, Observation, VideoReadReservation, now
from tests.test_industry_video import station
from tests.test_setup_trial import _ok
from tests.test_vertical_slice import manifest, publish

WAIT = 10


@pytest.fixture()
def pair(client, station, monkeypatch):
    workspace, app, current, _, sensor = station
    url = app + '/video-watch'
    first = current()
    north = first['channel_id']
    with Session(engine()) as db, db.begin():
        original = db.get(IndustryObservationGrant, first['grant_id'])
        north_source, extractor = original.source_id, original.extractor_id
        channel = MediaChannel(workspace_id=workspace, gateway_id=db.get(MediaChannel, north).gateway_id,
            path='ridge', data=dict(name='南坡', read_authorized=True, generation=1))
        db.add(channel)
        db.flush()
        south = channel.id

    source = publish(client, manifest('source', name='ridge_scores', allowed_agent_roles=['perception'],
        description='南坡图像识别', execution={'adapter':'upload'},
        specification={'source_type':'camera','timezone':'UTC'}))
    grant = dict(sensor, source_id=source['id'], extractor_id=extractor,
                 source='camera', metric='smoke_probability', threshold=.5)
    _ok(client.put(app+'/observation-grants', json=grant))

    def rows():
        return _ok(client.get(url))['rows']

    def command(row, action, channel_id=None):
        body = {k: row[k] for k in ('grant_id','version','grant_version')}
        if channel_id:
            option = next(c for c in row['channels'] if c['id'] == channel_id)
            body.update(channel_id=channel_id, monitoring_consent=option['monitoring_consent'])
        return client.put(url, json=dict(body, action=action))

    second, = [row for row in rows() if row['grant_id'] != first['grant_id']]
    assert command(second, 'start', north).status_code == 409
    _ok(command(second, 'start', south))
    assert {row['channel_id'] for row in rows() if row['current']} == {north, south}

    images = {}
    scores = {north:.71, south:.89}
    for channel_id, color in [(north,'green'), (south,'orange')]:
        buf = BytesIO()
        Image.new('RGB', (120,90), color).save(buf, 'JPEG')
        images[channel_id] = buf.getvalue()

    def capture(gateway, channel, validate, seconds):
        validate()
        return [(now(), images[channel.id])]

    def infer(batch, context, pins, validate=None):
        if validate:
            validate()
        channel_id = context['source_id']
        assert context['scope_id'] == workspace and batch[0][1] == images[channel_id]
        return [dict(smoke_probability=scores[channel_id], secondary_score=.9,
                     alarm=True, follow_up=True, category='broad', reason='云雾干扰待核实')]

    monkeypatch.setattr(worker, 'capture', capture)
    monkeypatch.setattr(worker, 'infer', infer)
    return SimpleNamespace(workspace=workspace, url=url, north=north, south=south,
        grants=app+'/observation-grants', north_grant=dict(grant, source_id=north_source),
        rows=rows, command=command, capture=capture, infer=infer, images=images, scores=scores,
        sources={north:north_source, south:source['id']})


def assert_evidence(client, pair, expected, retry=False):
    """Read with a new session. A failed/revoked read still consumes its own budget."""
    rows = {row['channel_id']:row for row in pair.rows()}
    with Session(engine()) as db:
        def local(model):
            return list(db.scalars(select(model).filter_by(workspace_id=pair.workspace)))
        receipts = local(VideoReadReservation)
        assert Counter(r.channel_id for r in receipts) == Counter({pair.north:2 if retry else 1, pair.south:1})
        assert len({r.request_key for r in receipts}) == len(receipts)
        assert len({r.source_key for r in receipts}) == 2
        signals = {o.id:o for o in local(Observation)}
        reviews = {f.signal:f for f in local(FireFrame)}
        frames = [e for e in local(Audit) if e.action == 'industry.video.frame']
        assert len(frames) == len(signals) == len(reviews) == len(expected)
        assert {e.object_id for e in frames} == set(signals) == set(reviews)
        assert {o.source_id for o in signals.values()} == {pair.sources[c] for c in expected}
        for e in frames:
            watch = db.get(IndustryVideoWatch, e.data['watch'])
            receipt = db.get(VideoReadReservation, e.data['receipt'])
            channel = watch.channel_id
            assert channel in expected and receipt.channel_id == channel
            assert receipt.data['receipt']['authority']['channel_id'] == channel
            assert receipt.id == watch.data['receipt'] and receipt.source_key == e.data['endpoint']
            assert signals[e.object_id].source_id == pair.sources[channel]
            assert reviews[e.object_id].data['sha'] == sha256(pair.images[channel]).hexdigest()
            assert rows[channel]['latest']['score'] == pair.scores[channel]
            assert rows[channel]['frame']['signal'] == e.object_id
    for channel in expected:
        row = rows[channel]
        signal = row['frame']['signal']
        assert client.get(pair.url+'/'+row['grant_id']+'/frame/'+signal).content == pair.images[channel]
        other = rows[pair.south if channel == pair.north else pair.north]
        assert client.get(pair.url+'/'+other['grant_id']+'/frame/'+signal).status_code == 404


def test_two_reads_overlap_without_double_claim(client, pair, monkeypatch):
    entered = {channel:Event() for channel in pair.images}
    release = Event()
    def capture(gateway, channel, validate, seconds):
        entered[channel.id].set()
        assert release.wait(WAIT)
        return pair.capture(gateway, channel, validate, seconds)
    monkeypatch.setattr(worker, 'capture', capture)
    threads = worker.kick(pair.workspace)
    additional = ()
    try:
        assert len(threads) == 2
        assert all(event.wait(WAIT) for event in entered.values())
        assert all(row['reading'] for row in pair.rows())
        additional = worker.kick(pair.workspace)
        assert not additional
        assert not worker.watch_once(pair.workspace)
    finally:
        release.set()
        for thread in threads + additional:
            thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert_evidence(client, pair, set(pair.images))


@pytest.mark.parametrize('action', ['stop', 'revoke'])
def test_stopped_camera_cannot_commit_inflight_result(client, pair, monkeypatch, action):
    detected, release, returned = Event(), Event(), Event()
    def infer(batch, context, pins, validate=None):
        result = pair.infer(batch, context, pins, validate)
        if context['source_id'] == pair.north:
            detected.set()
            assert release.wait(WAIT)
            returned.set()
        return result
    monkeypatch.setattr(worker, 'infer', infer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker.watch_once, pair.workspace) for _ in range(2)]
        try:
            assert detected.wait(WAIT)
            north = next(row for row in pair.rows() if row['channel_id'] == pair.north)
            if action == 'stop':
                _ok(pair.command(north, 'stop'))
            else:
                _ok(client.put(pair.grants, json=dict(pair.north_grant,
                    bound=False, version=north['grant_version'])))
        finally:
            release.set()
        assert all(job.result(timeout=WAIT) for job in jobs)
    # watch_once handles inference exceptions internally. A timed-out test
    # barrier must never count as rejecting a valid result after revocation.
    assert returned.is_set()
    assert {r['channel_id'] for r in pair.rows() if r['current']} == {pair.south}
    assert_evidence(client, pair, {pair.south})


def test_stalled_camera_does_not_block_peer_and_can_retry(client, pair, monkeypatch):
    stalled, release = Event(), Event()
    def capture(gateway, channel, validate, seconds):
        if channel.id == pair.north:
            stalled.set()
            assert release.wait(WAIT)
            raise TimeoutError()
        return pair.capture(gateway, channel, validate, seconds)
    monkeypatch.setattr(worker, 'capture', capture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(worker.watch_once, pair.workspace) for _ in range(2)]
        try:
            assert stalled.wait(WAIT)
            done, pending = wait(jobs, timeout=WAIT, return_when=FIRST_COMPLETED)
            assert len(done) == len(pending) == 1
            assert_evidence(client, pair, {pair.south})
        finally:
            release.set()
        assert all(job.result(timeout=WAIT) for job in jobs)
    rows = {r['channel_id']:r for r in pair.rows()}
    assert rows[pair.north]['issue'] and not rows[pair.north]['frame']
    assert not rows[pair.south]['issue']
    with Session(engine()) as db:
        failed = db.scalars(select(Audit).filter_by(
            workspace_id=pair.workspace, action='industry.video.interrupted')).one()
        assert db.get(IndustryVideoWatch, failed.object_id).channel_id == pair.north
        assert failed.data['stage'] == 'capture' and failed.data['error'] == 'TimeoutError'
    monkeypatch.setattr(worker, 'capture', pair.capture)
    _ok(pair.command(rows[pair.north], 'check'))
    assert worker.watch_once(pair.workspace)
    assert_evidence(client, pair, set(pair.images), retry=True)


@pytest.mark.parametrize('interruption', ['quiet', 'timeout', 'expired_lease'])
def test_rearm_after_gap_without_repeating_unlocalized_alarms(station, monkeypatch, interruption):
    workspace, _, current, _, _ = station

    def make_due():
        with Session(engine()) as db, db.begin():
            watch = db.scalars(select(IndustryVideoWatch).filter_by(workspace_id=workspace)).one()
            watch.due = now() - timedelta(seconds=1)

    def sample(serial, mode='smoke'):
        def capture(gateway, channel, validate, seconds):
            if mode == 'timeout':
                raise TimeoutError()
            batch = []
            for i in range(5):
                buf = BytesIO()
                Image.new('RGB', (120,90), (serial*30, i*35, 60)).save(buf, 'JPEG')
                batch.append((now(), buf.getvalue()))
            return batch

        def infer(batch, context, pins, validate=None):
            # A single hit in a batch warrants an alarm but cannot establish
            # continuous, localized smoke. All other frames stay below threshold.
            hits = [mode == 'smoke' and i == 2 for i in range(len(batch))]
            return [dict(smoke_probability=.84 if hit else .01, secondary_score=.1,
                         alarm=hit, follow_up=hit, category='broad' if hit else 'insufficient',
                         reason='机位复查') for hit in hits]

        monkeypatch.setattr(worker, 'capture', capture)
        monkeypatch.setattr(worker, 'infer', infer)
        make_due()
        assert worker.watch_once(workspace)
        row = current()
        assert bool(row['issue']) == (mode == 'timeout')
        return row

    original = sample(1)['frame']
    assert sample(2)['frame'] == original
    if interruption == 'expired_lease':
        make_due()
        assert worker._claim(workspace)
    else:
        assert sample(3, interruption)['frame'] == original
    # A repeated JPEG on reconnection must not consume the next fresh alert.
    replay = sample(1)
    assert replay['latest'].get('duplicate') and replay['frame'] == original
    fresh = sample(4)['frame']
    assert fresh['signal'] != original['signal']
    assert sample(5)['frame'] == sample(6)['frame'] == fresh
    with Session(engine()) as db:
        signals = list(db.scalars(select(Observation.id).filter_by(workspace_id=workspace)))
        assert sorted(signals) == sorted([original['signal'], fresh['signal']])


def test_parallel_permits_exclude_writes_and_recheck_lease(client, pair, monkeypatch):
    """Hold one live permit while validating a peer on the same gateway and release."""
    from fastapi import HTTPException
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    from generic_agents.models import DomainInstance, MediaGateway, SetupMaterial

    entered = {channel: Event() for channel in pair.images}
    release = Event()

    def capture(gateway, channel, validate, seconds):
        entered[channel.id].set()
        assert release.wait(WAIT)
        return pair.capture(gateway, channel, validate, seconds)

    monkeypatch.setattr(worker, 'capture', capture)
    threads = worker.kick(pair.workspace)
    try:
        assert all(event.wait(WAIT) for event in entered.values())
        with Session(engine()) as first, first.begin():
            watches = {w.channel_id: w for w in first.scalars(
                select(IndustryVideoWatch).filter_by(workspace_id=pair.workspace, enabled=True))}
            args = {k: (worker._Authority(pair.workspace, w.actor_id), w.id, w.data['lease'], w.data['receipt'])
                    for k, w in watches.items()}
            row, grant, app, channel, gateway = worker._authorized_read(first, *args[pair.north], checking=True)
            with Session(engine()) as second, second.begin():
                second.execute(text("SET LOCAL lock_timeout = '500ms'"))
                other = worker._authorized_read(second, *args[pair.south], checking=True)
                assert other[4].id == gateway.id and other[3].id == pair.south
            # Publication, stop and revocation cannot race an in-flight permit.
            for model, identity in ((DomainInstance, grant.app_id), (SetupMaterial, app['source']['id']),
                                    (MediaGateway, gateway.id), (MediaChannel, channel.id),
                                    (IndustryObservationGrant, grant.id), (IndustryVideoWatch, row.id)):
                with pytest.raises(OperationalError) as locked, Session(engine()) as writer, writer.begin():
                    writer.scalar(select(model).filter_by(id=identity).with_for_update(nowait=True))
                assert locked.value.orig.sqlstate == '55P03'
            with Session(engine()) as stale, pytest.raises(HTTPException) as denied:
                worker._authorized_read(stale, *args[pair.north][:2], 'expired', args[pair.north][3], checking=True)
            assert denied.value.status_code == 409
        north = next(r for r in pair.rows() if r['channel_id'] == pair.north)
        _ok(pair.command(north, 'stop'))
        with Session(engine()) as revoked, pytest.raises(HTTPException) as denied:
            worker._authorized_read(revoked, *args[pair.north], checking=True)
        assert denied.value.status_code == 409
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=20)
    assert not any(t.is_alive() for t in threads)
    assert_evidence(client, pair, {pair.south})
