"""Offline, fixed half-scale probe of the archived FIRESENSE camera exposures."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time

from scripts.fire_alert_video import MANIFEST, checked, save
from scripts.fire_alert_windows import PLAN, RESPONSES

RECIPE = dict(manifest=MANIFEST, original_plan=PLAN, responses=RESPONSES,
              long_side=640, canvas=1280, neutral=114, threshold=.5)


def archive_inputs(archive, original):
    manifest = json.loads(checked(archive/'manifest.json', MANIFEST))
    checked(original/'plan.json', PLAN)
    chain = sha256()
    pairs = []
    for entry in manifest:
        key = entry['sha256']
        raw = (original/(key+'.json')).read_bytes()
        chain.update(sha256(raw).digest())
        old = json.loads(raw)
        if old['key'] != key or old['plan'] != PLAN:
            raise ValueError('Unexpected reference clip')
        path = (archive / entry['file']).resolve()
        if not path.is_relative_to(archive):
            raise ValueError('Archive traversal')
        pairs.append((entry, path, old['rows']))
    if chain.hexdigest() != RESPONSES:
        raise ValueError('Wrong ordered exposure ledger')
    return pairs


def init():
    import cv2
    from scripts import fire_lens_detect
    cv2.setNumThreads(1)
    fire_lens_detect.init()


def response(image):
    """Use one extra scale. Center in the static 1280 input, discard padding proposals."""
    import numpy as np
    from scripts import fire_lens_detect as lens
    batch, (x, y, w, h) = lens.pack(image, RECIPE['long_side'], True)
    edge = RECIPE['canvas']
    border = (edge-RECIPE['long_side'])//2
    padded = np.pad(batch, ((0,0),(0,0),(border,border),(border,border)),
                    constant_values=RECIPE['neutral']/255.)
    model = lens.pair.primary
    raw = model.model.run(None, {model.name:padded})[0]
    boxes = lens.decode(raw, (x+border, y+border, w, h))
    if not len(boxes):
        return 0., None
    best = boxes[boxes[:,4].argmax()].tolist()
    return best[4], best[:4]


def verify(old, measured):
    if len(old) != len(measured) or not old:
        raise ValueError('Missing exposures')
    for prior, row in zip(old, measured, strict=True):
        if (row['sha'] != prior['sha'] or row['frame'] != prior['frame']
                or row['at'] != prior['at'] or not 0 <= row['score'] <= 1
                or prior['alarm'] != (prior['primary'] >= RECIPE['threshold'])):
            raise ValueError('Wrong exposure or score')


def stats(old, measured):
    verify(old, measured)
    primary = {r['frame'] for r in old if r['alarm']}
    auxiliary = {r['frame'] for r in old if (r['secondary'] or 0.) >= RECIPE['threshold']}
    extra = {r['frame'] for r in measured if r['score'] >= RECIPE['threshold']}
    best = max(measured, key=lambda v:v['score'])
    return dict(samples=len(old), primary=len(primary), auxiliary=len(auxiliary),
                half=len(extra), new=len(extra-primary), combined=len(primary|extra),
                peak=best['score'], peak_time=best['at'], peak_box=best['box'])


def probe(entry, video, old, dest, pin):
    import cv2
    from PIL import Image
    from generic_agents.smoke_detector import _decode
    key = entry['sha256']
    checked(video, key)
    target = dest/(key+'.json')
    receipt = target.with_suffix('.sha')
    if receipt.exists():
        result = json.loads(checked(target, receipt.read_text()))
        if result['recipe'] != pin or result['key'] != key:
            raise ValueError('Mismatched checkpoint')
        return stats(old, result['rows'])
    wanted = {row['frame']:row for row in old}
    rows = []
    capture = cv2.VideoCapture(str(video))
    try:
        for index in range(entry['decoded_frames']):
            ok, bgr = capture.read()
            if not ok or bgr.shape[:2] != (entry['height'],entry['width']):
                raise ValueError('Changed video')
            if index not in wanted:
                continue
            prior = wanted[index]
            img = Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
            img.thumbnail((1280,720))
            stream = BytesIO()
            img.save(stream, format='JPEG', quality=72, optimize=False)
            jpeg = stream.getvalue()
            if sha256(jpeg).hexdigest() != prior['sha']:
                raise ValueError('Changed JPEG')
            start = time.monotonic()
            score, box = response(_decode(jpeg))
            rows.append(dict(frame=index, at=prior['at'], sha=prior['sha'], score=score,
                             box=box, elapsed=time.monotonic()-start))
        if capture.read()[0]:
            raise ValueError('Extra frames')
    finally:
        capture.release()
    report = stats(old, rows)
    digest = save(target, dict(recipe=pin, key=key, rows=rows))
    receipt.write_text(digest)
    return report


def run(archive, original, dest):
    import cv2
    import onnxruntime
    from scripts import fire_lens_detect, fire_bench
    data = archive_inputs(archive, original)
    dest.mkdir(mode=0o700,exist_ok=True,parents=True)
    plan = dict(**RECIPE, cv2=cv2.__version__, runtime=onnxruntime.__version__,
                model=fire_bench.PRIMARY, programs=[sha256(Path(f).read_bytes()).hexdigest()
                                                    for f in (__file__,fire_lens_detect.__file__)])
    pin = save(dest/'plan.json',plan)
    order = sorted(data,key=lambda r:(r[0]['file'][8:13] not in ('pos03','pos05'),r[0]['category']))
    results = {}
    with ProcessPoolExecutor(max_workers=2, initializer=init) as pool:
        work = [(e,pool.submit(probe,e,v,old,dest,pin)) for e,v,old in order]
        for entry, future in work:
            name = entry['file']
            summary = future.result()
            results[name] = summary
            print(name[8:13], summary['samples'], summary['primary'],summary['half'],
                  round(summary['peak'],4), flush=True)
    print(save(dest/'result.json', results))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive','original','dest'):
        parser.add_argument(name,type=Path)
    args = parser.parse_args()
    run(args.archive.resolve(),args.original.resolve(),args.dest.resolve())
