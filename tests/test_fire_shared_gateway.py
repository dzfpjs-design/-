"""Two authorized nodes sharing one local gateway, with genuine RTSP and model output."""
from contextlib import ExitStack
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.media_monitor import clock
from generic_agents.models import VideoReadReservation as Ticket
from generic_agents.video_read_boundary import checked
from tests import test_fire_rtsp_duty as wire
from tests.test_fire_gateway_burst import devices
from tests.test_fire_node_recovery import _launch, _wait
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def _sampling(wid, channels, workers, *, long_only):
    with Session(engine()) as db:
        rows = db.execute(select(Watch, Ticket).join(Ticket, Ticket.id == Watch.data['receipt'].as_string())
                          .where(Watch.workspace_id == wid, Ticket.workspace_id == wid, Watch.enabled)).all()
        at = clock(db)
        seen = {}
        for row, ticket in rows:
            info = row.data.get('capture') or {}
            if (not row.data.get('lease') or (row.data.get('stream_until') or 0) <= at.timestamp()
                    or info.get('receipt') != ticket.id or not info.get('samples')
                    or ticket.data['reader'] not in workers):
                continue
            if long_only and ticket.data['receipt']['request']['seconds'] != 900:
                continue
            assert row.data['keep_open'] and row.channel_id == ticket.channel_id
            assert ticket.source_key == row.data['endpoint']
            captured = datetime.fromisoformat(info['first'])
            assert checked(ticket).created_at <= captured <= at
            assert info["decode_samples"] == info["samples"]
            assert 0 <= info["max_decode_wait_us"] <= info["decode_wait_us"]
            assert captured <= datetime.fromisoformat(info["last"]) <= datetime.fromisoformat(
                info["last_received_at"]) <= at
            assert row.channel_id not in seen
            seen[row.channel_id] = (ticket.data['reader'], ticket.id, info['samples'],
                                    row.data['stream_until'], ticket.created_at, captured, at)
        return seen if channels <= seen.keys() else None


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') != 'shared', reason='Local multi-reader RTSP trial')
def test_shared_streams_keep_their_receipts_and_yield_on_failure(client, account, monkeypatch, tmp_path):
    target = make_url(os.environ['GA_DATABASE_URL'])
    assert target.host == '127.0.0.1' and target.database.startswith('ga_test_') and target == engine().url
    clips = wire.sources((Path(os.environ['GA_FIRE_TEMPORAL'])/'FIRESENSE').resolve(), True)
    assert len(clips) == 8
    for wid, url, _, change, _ in _station(client, account):
        _ok(change('stop'))
        subjects = list(dict(devices(client, url, count=8)))
        with ExitStack() as stack:
            api, rtsp, names, pubs = wire.gateway(stack, clips, tmp_path)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
            monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
            channels = set(wire.connect(client, url, subjects, names, api, rtsp, keep_open=True).values())
            assert len(channels) == 8
            env = dict(os.environ, GA_VIDEO_WATCH_READERS='4', GA_STORAGE_DIR=str(settings().storage_dir))
            args = [sys.executable, '-u', '-m', 'generic_agents.industry_video_node', '--workspace', wid, '--local']
            pin = subprocess.check_output([*args, '--prepare'], env=env, timeout=15, text=True).strip()
            args += ['--volume', pin]
            relay = stack.enter_context(httpx.Client(base_url=api, timeout=2, trust_env=False))

            def connected():
                paths = relay.get('/v3/paths/list').raise_for_status().json()['items']
                assert set(names) == {p['name'] for p in paths}
                return sorted(len(p['readers']) for p in paths)

            began = time.monotonic()
            readers = _launch(stack, args, env, [tmp_path/'one',tmp_path/'two'], began+25)
            first = _wait([*readers.values(), *pubs], began+65,
                          lambda: _sampling(wid, channels, readers, long_only=True))
            elapsed = time.monotonic()-began
            assert connected() == [1]*8
            time.sleep(16)
            engine().dispose()
            last = _sampling(wid, channels, readers, long_only=True)
            assert last and connected() == [1]*8
            assert all(last[c][:2] == first[c][:2] and last[c][2] > first[c][2]
                       and last[c][3] > first[c][3] for c in channels)
            print(f'8 steady streams after {elapsed:.2f}s, additional samples '
                  f'{sum(last[c][2]-first[c][2] for c in channels)} over 16s', flush=True)

            # No standby. The remaining reader must rotate to serve all four orphaned cameras.
            victim, proc = readers.popitem()
            lost = {c for c in channels if last[c][0] == victim}
            assert len(lost) == 4
            proc.kill()
            assert proc.wait(timeout=5) < 0
            with Session(engine()) as db:
                failed = clock(db)
                ends = {w.channel_id:w.data['stream_until'] for w in db.scalars(
                    select(Watch).where(Watch.workspace_id==wid, Watch.channel_id.in_(lost)))}
            assert max(ends.values()) <= failed.timestamp()+12.25
            resumed = {}

            def recovering():
                batch = _sampling(wid, set(), readers, long_only=False)
                for c in lost.intersection(batch):
                    owner, receipt, _, _, opened, captured, visible = batch[c]
                    assert owner != victim and receipt != last[c][1]
                    assert opened.timestamp() >= ends[c]
                    resumed.setdefault(c, [(t-failed).total_seconds() for t in (opened,captured,visible)])
                return lost == set(resumed)

            _wait([*readers.values(), *pubs], time.monotonic()+45, recovering)
            opened, captured, visible = map(max,zip(*resumed.values()))
            print(f'4 streams, last reservation {opened:.2f}s, first sample {captured:.2f}s, '
                  f'sample confirmed in database {visible:.2f}s', flush=True)
            assert 0 <= opened <= captured <= visible < 30
            engine().dispose()
            rows = _ok(client.get(url+'/video-watch'))['rows']
            observed = {r['channel_id']:r['latest'] for r in rows if r['current']}
            for channel in lost:
                assert datetime.fromisoformat(observed[channel]['at']) >= failed
                assert observed[channel]['count'] > 0 and 0 <= observed[channel]['score'] <= 1
            for c in channels:
                wire.stop(client,url+'/video-watch',c)
            _wait([*readers.values(), *pubs], time.monotonic()+15, lambda: connected() == [0]*8)
            engine().dispose()
            assert not any(r['active'] for r in _ok(client.get(url+'/video-watch'))['rows'])
