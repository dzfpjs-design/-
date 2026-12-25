"""Three actual H.264 streams in a disposable local workspace, never a field channel."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import time

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker, industry_video_inference as inference
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.fire_media_clock import UNKNOWN
from generic_agents.fire_watch_coverage import _ms
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_video import IndustryVideoWatch as Watch
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, Observation, now
from generic_agents.worker import process_once
from scripts.fire_wire_probe import checked, source
from tests.test_fire_gateway_burst import devices
from tests.test_fire_parallel_review import fail
from tests.test_fire_rtsp_duty import connect, gateway
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok

CLIPS = ("pos07", "pos04", "neg04")


def references(names):
    expected, pairs = {}, {}
    for name in names:
        for parent, variant, quality in (("GA_WIRE_ORIGINAL", "relay", 72),
                                         ("GA_WIRE_DETAIL", "relay90", 90)):
            directory = Path(os.environ[parent])/name/variant
            rows = json.loads(checked(directory/"frames.json", (directory/"frames.sha").read_text()))
            for row in rows:
                key = name, row["jpeg"]
                assert expected.setdefault(key, quality) == quality
                if quality == 90:
                    pairs.setdefault((name, row['paired']), set()).add(row['jpeg'])
    return expected, pairs


def verify(wid, sources, channels, clips, traces):
    report = {}
    with Session(engine()) as db:
        watches = list(db.scalars(select(Watch).filter_by(workspace_id=wid)))
        assert len(watches) == len(CLIPS)
        for watch in watches:
            channel = watch.channel_id
            subject = next(k for k, v in channels.items() if v == channel)
            sid = sources[subject]["source_id"]
            capture = watch.data["capture"]
            audit, = db.scalars(select(Audit).filter_by(workspace_id=wid, action="industry.video.captured",
                                                         object_id=watch.id))
            assert audit.data == capture and watch.data["lease"] is None and not watch.data.get("issue")
            permissions = capture["receipt"]
            entries = traces[channel]
            frames = [f for batch in entries for f in batch["frames"]]
            assert capture["samples"] == len(frames) > 50
            waits = [f["received_us"] - f["decoded_us"] for f in frames]
            assert min(waits) >= 0 and capture["decode_samples"] == len(waits)
            assert capture["decode_wait_us"] == sum(waits)
            assert capture["max_decode_wait_us"] == max(waits)
            assert _us(datetime.fromisoformat(capture["last_received_at"])) == frames[-1]["received_us"]
            # A camera joining between packets can lack the opening PTS.
            # Account for it separately and prove no valid exposure was invented.
            missing = [f["ordinal"] for f in frames if f["pts"] == UNKNOWN]
            assert not capture["resets"] and not capture["gaps"], (
                clips[channel], capture['samples'], capture['max_media_ms'], capture['max_receive_ms'],
                capture.get('jpeg', {}).get('reviewed_pairs',0))
            assert capture["missing"] == len(missing) and missing in ([], [1])
            opening = 0
            if missing:
                assert frames[0]["ordinal"] == 1 and capture["first_pts_us"] is None
                assert len(entries[0]["frames"]) == 1
                opening = frames[1]["received"] - frames[0]["received"]
                totals = watch.data["coverage"]["totals"]
                assert 0 < opening <= 2000 and sum(day[3] for day in totals.values()) >= opening
            valid = frames[len(missing):]
            assert all(0 < b["pts"]-a["pts"] <= 2_000_000 and b["ordinal"] > a["ordinal"]
                       for a, b in zip(valid, valid[1:]))
            hashes = {f["digest"] for f in frames}
            images = list(db.scalars(select(FireFrame).join(Observation, FireFrame.signal == Observation.id)
                                     .where(Observation.source_id == sid, FireFrame.workspace_id == wid)))
            assert all(photo.data["sha"] in hashes for photo in images)
            signals, decisions = [], []
            alerts = list(db.scalars(select(IndustryAlarm).join(Observation, Observation.id == IndustryAlarm.signal_id)
                                     .where(Observation.source_id == sid, IndustryAlarm.workspace_id == wid)
                                     .order_by(IndustryAlarm.created_at, IndustryAlarm.id)))
            for alert in alerts:
                signal = db.get(Observation, alert.signal_id)
                proof = db.scalar(select(Audit).filter_by(workspace_id=wid,
                                  object_id=signal.id, action="industry.video.frame"))
                assert proof and proof.data["receipt"] == permissions and signal.status == "processed"
                receipt = db.scalar(select(Audit).where(Audit.workspace_id == wid, Audit.object_id == alert.task_id,
                             Audit.action.in_(('industry.alert.created','industry.alert.linked')),
                             Audit.data['signal_id'].as_string() == signal.id))
                assert receipt is not None
                frame = proof.data
                delivered = datetime.fromisoformat(frame["reader_received_at"])
                assert signal.observed_at <= delivered <= alert.created_at
                if not frame.get("adjacent"):
                    sample, = [x for x in frames if x["ordinal"] == frame["media_clock"]["ordinal"]]
                    assert _us(signal.observed_at) == sample["decoded_us"]
                    assert _us(delivered) == sample["received_us"]
                decisions.append(dict(association=receipt.data.get('association'),
                    created=receipt.action=='industry.alert.created', category=frame.get('category'),
                    clock=frame.get('media_clock'), issue=frame.get('picture_issue'), box=frame.get('box'),
                    changed=bool(frame.get('view_changed')), missing=bool(frame.get('signal_missing')),
                    stored=any(f.signal == signal.id for f in images)))
                signals.append(round((alert.created_at-signal.observed_at).total_seconds(), 3))
            report[clips[channel]] = dict(batches=entries, alarms=signals, photos=len(images),
                                        tasks=len({a.task_id for a in alerts}), decisions=decisions,
                                        quality=capture.get("jpeg"), gaps=capture["gaps"],
                                        missing_pts=missing, unverified_opening_ms=opening)
    return report


@pytest.mark.skipif(not os.getenv("GA_QUALITY_TRIAL"), reason="requires isolated local gateway and frozen frames")
@pytest.mark.parametrize("mode", ["adaptive", "high", "standard", "same"])
def test_continuous_quality_roundtrip(client, account, monkeypatch, tmp_path, mode):
    retain = mode == 'same' and os.getenv('GA_DETAIL_RTSP') == '1'
    lossless = retain and os.getenv('GA_DETAIL_RTSP_RGB') == '1'
    repeat = retain and os.getenv('GA_DETAIL_REPEAT') == '1'
    selection = ('pos03', 'pos04', 'neg04') if mode == 'same' else CLIPS
    expected, pairs = references(selection)
    inputs = (Path(os.environ["GA_FIRE_TEMPORAL"])/"FIRESENSE").resolve()
    movies = [source(inputs, name)[1] for name in selection]
    traces, captured, reviews = {}, {}, []
    original = inference.inspect_detail

    def evaluate(stamp, raw, context, *args):
        channel = context['source_id']
        primary = captured[(channel, stamp)]
        detail = sha256(raw).hexdigest()
        value = original(stamp, raw, context, *args)
        if lossless:
            from io import BytesIO
            from PIL import Image
            # These small FIRESENSE images all fit. Reject another exposure or
            # fallback JPEG even if the classifier returned the same score.
            with Image.open(BytesIO(raw)) as image:
                assert image.format == 'PNG' and image.mode == 'RGB'
                standard = BytesIO()
                image.save(standard, format='JPEG', quality=72, optimize=False)
                assert sha256(standard.getvalue()).hexdigest() == primary
                if primary == '9184b1d180aaadb3467061f99543d4b6bad958503f45e81411a9177c0d083eda':
                    assert sha256(image.tobytes()).hexdigest() == '926fdf26a87335e52ad2692685839d9275624b2fd03860d0f97ac75b600e12b4'
            pairs[clips[channel], primary].add(detail)
        reviews.append(dict(clip=clips[channel], standard=primary, high=detail, primary=value['primary']))
        return value
    infer = worker.infer

    def observe(batch, context, *args):
        cid = context["source_id"]
        first = now()
        values = infer(batch, context, *args)
        finished = now()
        frames = []
        for (stamp, raw), received, clock, result in zip(batch, batch.deliveries, batch.media, values, strict=True):
            key = sha256(raw).hexdigest()
            captured[cid, stamp] = key
            frames.append(dict(pts=clock[0], ordinal=clock[1], digest=key, size=len(raw),
                               received=_ms(received), received_us=_us(received), decoded_us=_us(stamp),
                               view=result.get("view_check"), changed=result.get("view_changed", False),
                               quality=expected[clips[cid], key], alarm=result["alarm"],
                               weak=result["category"] == "weak",
                               ready_ms=round((finished-stamp).total_seconds()*1000, 2)))
        traces[cid].append(dict(frames=frames, compute_ms=round((finished-first).total_seconds()*1000, 2),
                                wait_ms=round((first-batch[-1][0]).total_seconds()*1000, 2)))
        return values

    monkeypatch.setattr(worker, "infer", observe)
    monkeypatch.setattr(inference, "inspect_detail", evaluate)
    monkeypatch.setattr(worker, "_blocked", fail)
    for station in _station(client, account):
        wid, url, _, change, _ = station
        _ok(change("stop"))
        sources = dict(islice(devices(client, url), len(CLIPS)))
        with ExitStack() as stack:
            if retain:
                from uuid import UUID
                monkeypatch.setattr(settings(), 'video_watch_detail_workspace', UUID(wid))
                monkeypatch.setattr(settings(), 'video_watch_detail_lossless', lossless)
            if repeat:
                movies = slow_repeat(movies, tmp_path, int(os.environ.get('GA_REPEAT_RATE',5)))
            api, rtsp, names, senders = gateway(stack, movies, tmp_path, encoded=not repeat, passthrough=repeat)
            monkeypatch.setenv("GA_MEDIA_ALLOWED_ORIGINS", api+","+rtsp)
            monkeypatch.setattr(settings(), "media_allowed_origins", api+","+rtsp)
            channels = connect(client, url, sources, names, api, rtsp)
            clips = dict(zip(channels.values(), selection, strict=True))
            traces.update({k: [] for k in clips})
            pool = stack.enter_context(ThreadPoolExecutor(len(CLIPS)))
            futures = [pool.submit(worker.watch_once, wid, picture_mode=None if retain or mode == "standard" else mode)
                       for _ in CLIPS]
            deadline = time.monotonic()+90
            while not all(f.done() for f in futures):
                for f in futures:
                    if f.done():
                        assert f.result()
                assert all(p.poll() is None for p in senders) and time.monotonic() < deadline
                if process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
                    process_workspace(wid)
                time.sleep(.08)
            assert all(f.result() for f in futures)
        while process_once(workspace_id=wid, kinds=["process_observation"], deliver=False):
            process_workspace(wid)
        engine().dispose()
        if retain:
            with Session(engine()) as db:
                stats = {clips[w.channel_id]:{k:v for k,v in w.data['capture'].items() if k != 'receipt'}
                         for w in db.scalars(select(Watch).filter_by(workspace_id=wid))}
            (Path(os.environ['GA_QUALITY_TRIAL'])/'timing.json').write_text(json.dumps(stats, allow_nan=False))
        report = verify(wid, sources, channels, clips, traces)
        total = _ok(client.get(url+"/alerts"))["total"]
        if retain:
            from generic_agents.fire_detail_review import Detail
            review_item = None
            with Session(engine()) as db:
                saved = db.scalars(select(Detail).filter_by(workspace_id=wid)).all()
                for watch in db.scalars(select(Watch).filter_by(workspace_id=wid)):
                    name = clips[watch.channel_id]
                    endpoint = url+'/video-watch/'+watch.grant_id+'/review'
                    queue = _ok(client.get(endpoint+'?view=detail'))
                    hints = _ok(client.get(endpoint+'?view=hints'))
                    shown = queue['frames'] + [f for f in hints['frames'] if 'detail_id' in f]
                    assert len(shown) == report[name]['quality'].get('reviewed_pairs', 0)
                    report[name]['paired'] = []
                    for item in shown:
                        pair = db.get(Detail, item['detail_id'])
                        path = endpoint+'/detail/'+pair.id
                        raw = client.get(path).content
                        reply = client.get(path+'/high')
                        assert reply.headers['content-type'] == ('image/png' if lossless else 'image/jpeg')
                        assert item.get('detail_lossless', False) is lossless
                        high = reply.content
                        assert sha256(raw).hexdigest() == pair.sha
                        assert sha256(high).hexdigest() in pairs[name, pair.sha]
                        assert pair.data['capture']['receipt'] == watch.data['capture']['receipt']
                        shot = pair.data['capture']['clock']
                        assert any(f['pts'] == shot['pts_us'] and f['ordinal'] == shot['ordinal']
                                   and f['digest'] == pair.sha for b in traces[watch.channel_id] for f in b['frames'])
                        if name == 'pos03':
                            review_item = (watch.grant_id, item, [pair.sha, sha256(high).hexdigest()])
                        report[name]['paired'].append(dict(standard=pair.sha, high=sha256(high).hexdigest(),
                            linked=bool(pair.linked), bytes=len(high)+(0 if pair.linked else len(raw)), **shot))
                assert len(saved) == sum(len(r['paired']) for r in report.values())
                assert not report['neg04']['paired'] and len(report['pos03']['paired']) <= 1
        out = Path(os.environ["GA_QUALITY_TRIAL"])/(mode+".json")
        out.write_text(json.dumps(dict(mode=mode, slowed=repeat,
                                       repeat_rate=int(os.environ.get("GA_REPEAT_RATE",5)) if repeat else None,
                                       data=report, reviews=reviews, alerts=total, field_evidence=False,
                                       acceptance=False, deploy=False), allow_nan=False))
        if repeat:
            assert len(report['pos03']['paired']) == 1 and not report['pos03']['alarms']
            if os.getenv('GA_PAIR_DESK') == '1':
                from tests.test_fire_detail_browser import visit
                grant_id, frame, hashes = review_item
                wire = dict(grant=grant_id, linked=bool(frame.get('hint')), folder=str(out.parent))
                before = sorted(t['id'] for t in _ok(client.get(url+'/tasks'))['items'])
                assert before
                visit(monkeypatch, url, wid, account, frame['id'], frame['review_cue'], hashes, wire,
                      lossless=lossless)
                engine().dispose()
                target = 'examined' if wire['linked'] else 'detail_done'
                base = url+'/video-watch/'+grant_id+'/review'
                record, = _ok(client.get(base+'?view='+target))['frames']
                assert record['id'] == frame['id'] and record['label']=='uncertain' and 'region' not in record
                assert _ok(client.get(url+'/alerts'))['total'] == total
                assert sorted(t['id'] for t in _ok(client.get(url+'/tasks'))['items']) == before
        assert total > 0 and report["pos04"]["alarms"] and not report["neg04"]["alarms"]
        if mode == "same":
            assert reviews and any(item['clip'] == 'pos03' for item in reviews)
            assert all(item['high'] in pairs[item['clip'], item['standard']] for item in reviews)
        for name, row in report.items():
            seq = [f for batch in row["batches"] for f in batch["frames"]]
            high = sum(f["quality"] == 90 for f in seq)
            status = row["quality"]
            if mode == "standard":
                assert not status and not high
                continue
            assert status["bytes"] == sum(f["size"] for f in seq)
            assert status["high"] == high and status["standard"] == len(seq)-high
            assert not status["dropped"] and not status["fallback"]
            if mode == 'same':
                assert not high and status['supported'] <= status['examined']
                if lossless:
                    assert status['lossless'] == status['examined'] and not status['lossless_fallback']
                    assert not status['unavailable']
                assert status['requested'] == status['examined']+status['expired']+status['unavailable']
                if name == 'neg04':
                    assert not status['supported']
            elif mode == "high":
                assert high == len(seq)
            else:
                assert seq[0]["quality"] == 72 and status["requests"] <= 5
                if name == "pos07":
                    assert status["requests"] and 0 < high < len(seq)

def _us(stamp):
    return _ms(stamp)*1000 + stamp.microsecond%1000


def slow_repeat(movies, directory, rate):
    """Diagnostic cadence only. Replay the opened GOPs at a controlled rate, preserving encoded bytes."""
    assert rate in (3,5)
    from fractions import Fraction
    import av
    from scripts.fire_wire_probe import encode
    encoded = []
    for i, movie in enumerate(movies):
        target = directory/f'feed-{i}.mkv'
        encode(os.environ['GA_FIRE_ENCODER'], movie, target)
        encoded.append(target)
    repeat = directory/'repeat.mkv'
    with av.open(str(encoded[0])) as src, av.open(str(repeat), 'w') as dst:
        track = dst.add_stream_from_template(src.streams.video[0])
        group = list(islice(src.demux(video=0), 160, 173))
        assert len(group) == 13 and group[0].is_keyframe
        # A short container loop inherits the original 15 fps final packet duration.
        # Stamp every packet, including the last-to-first transition, at the chosen rate.
        for n in range(rate*90):
            source_packet = group[n % len(group)]
            packet = av.Packet(bytes(source_packet))
            packet.stream = track
            packet.is_keyframe = source_packet.is_keyframe
            packet.time_base = Fraction(1, rate)
            packet.pts = packet.dts = n
            packet.duration = 1
            dst.mux(packet)
    return [repeat, *encoded[1:]]
