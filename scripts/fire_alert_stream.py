"""Offline-only continuous replay of four verified public clips on an owned loopback relay."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_hex
import socket
import subprocess
import tempfile
import time
from uuid import uuid4

from scripts.fire_alert_video import MANIFEST, checked

CLIPS = ('pos/testpos04.820.avi', 'pos/testpos02.818.avi',
         'pos/testpos07.823.avi', 'neg/testneg04.810.avi')


def inputs(root):
    manifest = json.loads(checked(root / 'manifest.json', MANIFEST))
    sources = {one['file']: one for one in manifest}
    paths = []
    for key in CLIPS:
        video = (root / key).resolve()
        if not video.is_relative_to(root):
            raise ValueError('Archive link escaped')
        checked(video, sources[key]['sha256'])
        paths.append(video)
    return paths


def spawn(stack, cmd, **options):
    def stop(child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        for pipe in (child.stdin, child.stdout):
            if pipe:
                pipe.close()
    child = subprocess.Popen(cmd, env={'PATH':os.defpath, 'LANG':'C.UTF-8'},
                             stderr=subprocess.DEVNULL, **options)
    stack.callback(stop, child)
    return child


def relay(stack, binary):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    names = ['clip'+token_hex(12) for _ in CLIPS]
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    config = folder / 'mediamtx.yml'
    config.write_text(f'rtspAddress: 127.0.0.1:{port}\nrtspTransports: [tcp]\nwriteQueueSize: 2048\n'
                      'api: no\nrtmp: no\nsrt: no\nwebrtc: no\nhls: no\nmoq: no\npaths:\n'
                      + ''.join(f'  {name}:\n' for name in names))
    child = spawn(stack, [str(binary), str(config)], stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    for _ in range(50):
        if child.poll() is not None:
            raise RuntimeError('Local relay startup failed')
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=.1):
                return [f'rtsp://127.0.0.1:{port}/'+name for name in names]
        except OSError:
            time.sleep(.1)
    raise TimeoutError('No local relay')


def monitor(url, start, scope, pins, decoder):
    from generic_agents.instance_live_video import _read_frame
    from generic_agents import instance_live_video_runner as runner
    from generic_agents.industry_video_inference import infer
    context = dict(scope_id=scope, source_id=str(uuid4()), view_id=token_hex(32), threshold=.5)
    records = []
    def score(batch):
        frames = [(stamp, raw) for stamp, raw, _ in batch]
        scores = infer(frames, context, pins)
        ready = time.monotonic()-start
        for (_,raw,at), result in zip(batch, scores, strict=True):
            records.append(dict(at=round(at,4), ready=round(ready,4), jpeg=sha256(raw).hexdigest(),
                           score=result['smoke_probability'], alarm=result['alarm'],
                           recovered=bool(result.get('compute_recovered'))))

    with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as scorer:
        proc = spawn(stack, [str(decoder), '-u', runner.__file__],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        proc.stdin.write(json.dumps(dict(url=url, parent_pid=os.getpid(), watch=True)).encode()+b'\n')
        proc.stdin.close()
        deadline = start+71
        pending, batch, reason = [], [], 'cutoff'
        while time.monotonic() < deadline:
            try:
                raw = _read_frame(proc, min(deadline, time.monotonic()+8))
            except EOFError:
                reason = 'eof'
                break
            except TimeoutError:
                if time.monotonic() < deadline - .02:
                    raise
                break
            batch.append((datetime.now(timezone.utc), raw, time.monotonic()-start))
            if len(batch)==5:
                pending.append(scorer.submit(score, batch))
                batch = []
                if len(pending)>=3:
                    pending.pop(0).result()
        if batch:
            pending.append(scorer.submit(score,batch))
        for future in pending:
            future.result()
        if not records or records[-1]['at'] < 50:
            raise RuntimeError('Incomplete recording playback')
    return dict(stop=reason,rows=records)


def measure(archive, binary, ffmpeg):
    from generic_agents.industry_video_inference import runtime
    from generic_agents.fire_inference_worker import close_workers
    from scripts.fire_bench import PRIMARY, SECONDARY
    paths = inputs(archive)
    _,decoder,config = runtime()
    pins = [PRIMARY,SECONDARY]
    if pins != [config['GA_SMOKE_'+kind+'_SHA256'] for kind in ('PRIMARY','SECONDARY')]:
        raise ValueError('Different smoke models')
    scope = str(uuid4())
    with ExitStack() as stack:
        stack.callback(close_workers)
        addresses = relay(stack,binary)
        start = time.monotonic()
        publishers = [spawn(stack,[str(ffmpeg),'-nostdin','-loglevel','error','-re','-i',str(path),
            '-an','-c:v','libx264','-tune','zerolatency','-g','5','-bf','0','-preset','veryfast',
            '-crf','13','-pix_fmt','yuv420p','-f','rtsp','-rtsp_transport','tcp',url],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL) for path,url in zip(paths,addresses,strict=True)]
        time.sleep(1.6)
        if any(p.poll() is not None for p in publishers):
            raise RuntimeError('Local playback startup failed')
        with ThreadPoolExecutor(max_workers=4) as workers:
            jobs = [workers.submit(monitor,url,start,scope,pins,decoder) for url in addresses]
            data = {key:job.result() for key,job in zip(CLIPS,jobs,strict=True)}
        for key, pub in zip(CLIPS,publishers,strict=True):
            if pub.poll() not in (None,0) or (data[key]['stop']=='eof' and pub.wait(timeout=3)!=0):
                raise RuntimeError('Unexpected end of stream')
        return dict(manifest=MANIFEST,models=pins,provider=config.get('GA_SMOKE_PROVIDER','cpu'),
                    source=sha256(Path(__file__).read_bytes()).hexdigest(),clips=data)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('archive','relay','ffmpeg','output'):
        parser.add_argument(arg,type=Path)
    args=parser.parse_args()
    if args.output.exists():
        parser.error('Choose a new report path')
    answer=measure(args.archive.resolve(),args.relay.resolve(),args.ffmpeg.resolve())
    encoded=json.dumps(answer,sort_keys=True,allow_nan=False,separators=(',',':')).encode()
    with args.output.open('xb') as target:
        target.write(encoded)
    print(sha256(encoded).hexdigest())
    for key,clip in answer['clips'].items():
        alarms=[r for r in clip['rows'] if r['alarm']]
        print(key,len(clip['rows']),clip['stop'],len(alarms),alarms[0]['at'] if alarms else '-')
