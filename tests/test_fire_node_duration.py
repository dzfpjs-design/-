"""Dedicated-reader rotation using PostgreSQL claims, receipts and node checks."""
import hashlib

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video as video
from generic_agents import industry_video_node as node
from generic_agents import industry_video_worker as worker
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.models import MediaChannel, MediaGateway, VideoReadReservation
from tests.test_fire_continuous_watch import picture, start
from tests.test_fire_watch_fleet import populate
from tests.test_industry_video import station  # noqa: F401


@pytest.fixture
def dedicated(client, station, monkeypatch, tmp_path):  # noqa: F811
    wid = station[0]
    files = {}
    for i, (key, pin) in enumerate(zip(node._MODELS, node._PINS, strict=True)):
        path = tmp_path / str(i)
        path.write_bytes(bytes([i]))
        files[key] = str(path)
        files[pin] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(node, 'runtime', lambda: (None, None, files))
    api = 'http://127.0.0.1:9997'
    monkeypatch.setattr(settings(), 'media_allowed_origins', api + ',rtsp://127.0.0.1:8554')
    monkeypatch.setattr(settings(), 'video_watch_readers', 4)
    with Session(engine()) as db, db.begin():
        gateway = db.scalar(select(MediaGateway).filter_by(workspace_id=wid))
        gateway.data = dict(gateway.data, api_origin=api)
    reader = node.Reader(wid, True)
    monkeypatch.setattr(video, 'models', lambda: list(reader.pins))
    monkeypatch.setattr(worker, 'models', video.models)
    start(client, station)
    populate(wid, 8)
    with node.lifetime() as lock:
        reader.lock = lock
        yield reader


def _hill(db, wid):
    return db.execute(select(Watch, MediaChannel).join(MediaChannel, MediaChannel.id == Watch.channel_id)
                      .where(Watch.workspace_id == wid, MediaChannel.path == 'hill')).one()


def _partition(db, wid, kind):
    # Four more enabled stations are not due yet. They must count whenever
    # this reader could eventually claim them, including on a second gateway.
    watches = db.execute(select(Watch, MediaChannel).join(MediaChannel, MediaChannel.id == Watch.channel_id)
                         .where(Watch.workspace_id == wid, MediaChannel.path >= 'ridge005')).all()
    assert len(watches) == 4
    if kind == 'models':
        for watch, _ in watches:
            watch.data = dict(watch.data, models=[watch.data['models'][0], 'c'*64])
        return
    gateway = db.get(MediaGateway, watches[0][1].gateway_id)
    origins = {'api_origin': 'http://127.0.0.1:9998', 'rtsp_origin': 'rtsp://127.0.0.1:8555'}
    changes = {kind: origins[kind]} if kind in origins else {}
    other = MediaGateway(workspace_id=wid, status='ready', data=dict(gateway.data, name='西站', **changes))
    db.add(other)
    db.flush()
    for _, channel in watches:
        channel.gateway_id = other.id


@pytest.mark.parametrize('kind,capacity,expected', [
    ('api_origin', 4, 60), ('rtsp_origin', 4, 60), ('models', 4, 60),
    ('both_allowed', 4, 12), ('both_allowed', 8, 30),
])
def test_duration_follows_claim_scope_including_future_turns(dedicated, monkeypatch, kind, capacity, expected):
    wid = dedicated.scope
    monkeypatch.setattr(settings(), 'video_watch_readers', capacity)
    with Session(engine()) as db, db.begin():
        _partition(db, wid, kind)
    with Session(engine()) as db:
        row, _ = _hill(db, wid)
        assert worker._duration(db, row) == (12 if capacity == 4 else 30)
    seen = []

    def read(gateway, channel, deadline, permit, submit):
        permit()
        submit(picture('green'))
        seen.append(channel.id)

    monkeypatch.setattr(worker, 'read_segment', read)
    assert worker.watch_once(wid, node=dedicated)
    with Session(engine()) as db:
        row, channel = _hill(db, wid)
        ticket, = db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid))
        assert seen == [channel.id] == [ticket.channel_id]
        assert ticket.data['reader'] == dedicated.identity
        assert ticket.data['receipt']['request']['seconds'] == expected
        assert row.data.get('latest') and not row.data.get('issue')


@pytest.mark.parametrize('change', ['revoke', 'models'])
def test_long_segment_does_not_keep_permission_after_change(dedicated, monkeypatch, change):
    wid = dedicated.scope
    with Session(engine()) as db, db.begin():
        _partition(db, wid, 'api_origin')
    entered = []

    def read(gateway, channel, deadline, permit, submit):
        permit()
        with Session(engine()) as db, db.begin():
            watch, source = _hill(db, wid)
            if change == 'revoke':
                source.data = dict(source.data, read_authorized=False)
            else:
                watch.data = dict(watch.data, models=['d'*64, watch.data['models'][1]])
        entered.append(channel.id)
        submit(picture('green'))

    monkeypatch.setattr(worker, 'read_segment', read)
    assert worker.watch_once(wid, node=dedicated)
    with Session(engine()) as db:
        row, channel = _hill(db, wid)
        ticket, = db.scalars(select(VideoReadReservation).filter_by(workspace_id=wid))
        assert entered == [channel.id]
        assert ticket.data['receipt']['request']['seconds'] == 60
        assert not row.data.get('latest') and row.data['issue'] and not row.data.get('lease')
