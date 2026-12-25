"""Local-only FIRESENSE pos05 prefix, native RTSP to human referral on a disposable DB."""
from contextlib import ExitStack
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import os
import subprocess
import sys
import time


def prefix(source, target, plan):
    """Keep native timestamps and compressed packets. Pad only with verified neutral video."""
    import av
    head, step, tail = plan['head'], plan['step'], plan['tail']
    rows, guard = plan['frames'], plan['neutral']
    expected = [(t, guard) for t in range(0, head, step)]
    expected.extend((head+r['ms'], r['jpeg']) for r in rows)
    last = expected[-1][0]
    with av.open(source) as feed, av.open(target, 'w', format='matroska') as out:
        track = out.add_stream_from_template(feed.streams.video[0])

        def emit(raw, key, ms):
            packet = av.Packet(raw)
            packet.is_keyframe = key
            packet.stream = track
            packet.time_base = Fraction(1, 1000)
            packet.pts = packet.dts = ms
            out.mux(packet)

        packets = feed.demux(video=0)
        for ms, _ in expected:
            p = next(packets)
            assert p.size and p.pts == p.dts and round(p.pts*p.time_base*1000) == ms
            if ms == 0:
                assert p.is_keyframe
                neutral = bytes(p)
            emit(bytes(p), p.is_keyframe, ms)
        for t in range(step, tail+1, step):
            emit(neutral, True, last+t)
            expected.append((last+t, guard))
    with av.open(target) as stream:
        decoded = stream.decode(video=0)
        for ms, sha in expected:
            f = next(decoded)
            assert round(f.pts*f.time_base*1000) == ms
            image = f.to_image()
            image.thumbnail((1280, 720))
            buf = BytesIO()
            image.save(buf, format='JPEG', quality=72, optimize=False)
            assert sha256(buf.getvalue()).hexdigest() == sha
        assert next(decoded, None) is None


if __name__ == '__main__':
    # The PyAV interpreter does not require the database or the test suite.
    prefix(sys.argv[1], sys.argv[2], json.load(sys.stdin))
    sys.exit(0)


import pytest

from generic_agents.config import settings
from generic_agents.db import engine
from scripts import fire_singlepass as trial
from tests import test_fire_rtsp_duty as duty
from tests import test_fire_singlepass as once


@pytest.mark.skipif(os.getenv('GA_DUTY_CLIP') != '1', reason='Requires local pinned pos05 and video stack')
def test_repeated_sighting_to_manual_referral(client, account, monkeypatch, tmp_path):
    from tests.test_fire_duty_browser import exercise

    assert engine().url.host == '127.0.0.1' and engine().url.database.startswith('ga_test_')
    directory = Path(os.environ['GA_DUTY_RESULTS'])
    directory.mkdir(mode=0o700, exist_ok=True)
    assert not any(directory.iterdir())
    source, ref = once.read(Path(os.environ['GA_DUTY_SOURCE']), 'pos05', once.SMOKE_SEAL)
    # A drawn outline appears from zero-based frame 36. Never publish those frames.
    frames = ref['frames'][:36]
    assert len({f['jpeg'] for f in frames}) == 36 and frames[-1]['ms'] == 7462
    clip = tmp_path/'prefix.mkv'
    plan = dict(head=trial.HEAD_MS, step=trial.GUARD_STEP, tail=trial.TAIL_MS,
                frames=frames, neutral=ref['neutral'])
    subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'], __file__, str(source), str(clip)],
                   input=json.dumps(plan), text=True, check=True, timeout=30)
    for station in duty._station(client, account):
        wid, url, current, change, _ = station
        duty._ok(change('stop'))
        mapping = dict(duty.devices(client, url, count=1))
        with ExitStack() as stack:
            api, rtsp, paths, senders = duty.gateway(stack, [clip], tmp_path, repeat=False, passthrough=True)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
            monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
            channels = duty.connect(client, url, mapping, paths, api, rtsp, keep_open=True)
            endpoint = url+'/video-watch'
            inbox = endpoint+'/smoke-review'
            assert not duty._ok(client.get(inbox))['items']
            with duty.runner(wid, tmp_path, trace=True) as worker:
                sender, = senders
                assert sender.wait(timeout=60) == 0
                time.sleep(2)
                assert worker.poll() is None
            engine().dispose()
            stats, = once.persisted(wid, mapping, channels).values()
            rows = [json.loads(s) for s in (tmp_path/'committed.jsonl').read_text().splitlines()]
            assert {r['channel'] for r in rows} == set(channels.values())
            assert {r['receipt'] for r in rows} == stats['segments'].keys()
            for receipt, capture in stats['segments'].items():
                once.check_receipt(rows, receipt, capture)
            evidence = once.outcome(dict(ref, frames=frames, exposure_seconds=frames[-1]['ms']/1000),
                                    rows, stats)
            assert not evidence['alarms'] and not evidence['tasks'] and not evidence['alert_samples']
            items = duty._ok(client.get(inbox))['items']
            assert items
            frame = items[0]
            candidates = []
            for item in items:
                photo = client.get(endpoint+'/'+item['grant_id']+'/review/hint/'+item['id'])
                assert photo.status_code == 200 and item['grant_id']==frame['grant_id']
                digest = sha256(photo.content).hexdigest()
                match = [i for i,f in enumerate(frames) if f['jpeg']==digest]
                assert len(match)==1 and match[0] in evidence['frames'] and digest in stats['hints']
                candidates.append(dict(index=match[0],box=item['review_cue'],interval_ms=item['interval_ms']))
            trial.save(directory/'candidates.json',candidates)
            assert frame['review_cue'] and frame['interval_ms'] > 0 and not frame['label']
            path = endpoint+'/'+frame['grant_id']+'/review/hint/'+frame['id']
            assert current.staff.get(path).status_code == 403
            index = candidates[0]['index']
            sha = frames[index]['jpeg']
            following = frames[candidates[1]['index']]['jpeg'] if len(candidates)>1 else None
            exercise(client, station, monkeypatch, account, directory, frame, sha, width=807, following=following)
            duty.stop(client, endpoint, next(iter(channels.values())))
            assert client.get(inbox+'?frame_id='+frame['id']).status_code == 409
            trial.save(directory/'clip.json', dict(input=once.SMOKE_SEAL, clip='pos05', last_index=35,
                reviewed_index=index, reviewed_sha=sha, interval_ms=frame['interval_ms'],
                paired=bool(frame.get('comparison')), before_decision=evidence))
