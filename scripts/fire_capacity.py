"""Offline burst test for the local watch decoder's five-image inference contract.

Uses independent worker processes and the real model pair, not an RTSP benchmark.
All sources are load slots reusing a local clip. A slot is not a new labelled fire.
"""
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
from pathlib import Path
import argparse
import json
import os
import time


def _init(path, provider='cpu'):
    global images, detector
    import cv2
    from generic_agents.fire_compute import load_detector
    detector = load_detector(provider)
    images = []
    source = cv2.VideoCapture(str(path))
    try:
        for _ in range(81):
            ok, frame = source.read()
            if not ok:
                break
            ok, jpg = cv2.imencode('.jpg',cv2.resize(frame,(1080,720),interpolation=cv2.INTER_AREA),
                                   [cv2.IMWRITE_JPEG_QUALITY,72])
            if not ok:
                raise ValueError('cannot encode batch')
            images.append(jpg.tobytes())
    finally:
        source.release()
    if len(images) < 5:
        raise ValueError('not enough frames')


def _batch(slot):
    start = time.perf_counter()
    stamp = datetime.now(timezone.utc)
    for i in range(5):
        result=detector.analyze(images[(slot*5+i)%len(images)],captured_at=stamp+timedelta(seconds=i*.5),
                         scope_id='load',source_id=str(slot),view_id='load',threshold=.5)
        if result['secondary_score'] is None:
            raise ValueError('No auxiliary result')
    return time.perf_counter()-start


def measure(clip, directory, slots=295, workers=4, provider='cpu'):
    if not 1 <= workers <= 16 or not 1 <= slots <= 5000:
        raise ValueError('invalid capacity request')
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    with clip.open('rb') as stream:
        info=dict(clip=file_digest(stream,'sha256').hexdigest(),slots=slots,workers=workers,provider=provider,
                  models=[os.environ[f'GA_SMOKE_{s}_SHA256'] for s in ('PRIMARY','SECONDARY')])
    if (directory/'progress.json').exists():
        raise FileExistsError('choose a new output directory for each burst')
    started=time.perf_counter()
    def update(**stats):
        tmp=directory/'progress.tmp'
        tmp.write_text(json.dumps(dict(info,**stats)))
        tmp.replace(directory/'progress.json')
    update(complete=False,finished=0)
    values=[]
    with ProcessPoolExecutor(max_workers=workers,initializer=_init,initargs=(clip,provider)) as pool:
        futures={pool.submit(_batch,n):n for n in range(slots)}
        with (directory/'batches.jsonl').open('x') as file:
            for future in as_completed(futures):
                try:
                    seconds=future.result()
                except Exception as exc:
                    update(complete=False,finished=len(values),failed=type(exc).__name__)
                    raise
                elapsed=time.perf_counter()-started
                file.write(json.dumps(dict(slot=futures[future],seconds=seconds,elapsed=elapsed))+'\n')
                file.flush()
                values.append((seconds,elapsed))
                update(complete=False,finished=len(values),elapsed=elapsed)
    elapsed=values[-1][1]
    update(complete=True,finished=len(values),elapsed=elapsed,
           within_60s=sum(t<=60 for _,t in values),
           p95_seconds=sorted(t for t,_ in values)[int(.95*(len(values)-1))],
           frames_per_second=5*len(values)/elapsed)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('clip',type=Path)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--slots',type=int,default=295)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--provider',choices=('cpu','coreml'),default='cpu')
    args=parser.parse_args()
    measure(**vars(args))
