"""Compare two encodings of the same archived photo at the current detector heads."""
import argparse
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

from generic_agents.fire_watch_focus import location, review_cue
from generic_agents.smoke_sequence import _aligned
from scripts.fire_bench import PRIMARY, SECONDARY, _read, checksum, save
from scripts.fire_prior_cues import checked, require


def points(folder, plan_pin, annotations, truth_pin):
    sealed = checked(folder/'sealed.json', plan_pin)
    plan = checked(folder/'plan.json', sealed['plan'])
    from scripts.fire_auxiliary_score import FRAMES, archive
    require(plan['source'] == FRAMES and truth_pin == archive.TIMELINE
            and plan['models'] == [PRIMARY, SECONDARY])
    rows = checked(annotations, truth_pin)
    marked = {r['key']: r for r in rows if r['truth'] and 0 <= r['t'] <= 60}
    require(len(marked) == 49)
    lookup = {}
    for name, pin in sorted(sealed['parts'].items()):
        require(Path(name).name == name)
        block = checked(folder/name, pin)
        require(block['plan'] == sealed['plan'])
        for r in block['rows']:
            if r['key'] in marked:
                require(r['key'] not in lookup)
                lookup[r['key']] = r
    selected = [(name, marked[key], lookup[key]) for name, key in plan['images'] if key in marked]
    require(len(selected) == len(marked) == len({row['key'] for _, row, _ in selected}))
    return plan, selected


class Head:
    """Observe a single real model call without replacing its result."""
    def __init__(self, model):
        self.backend = model
        self.values = None

    def run(self, *args):
        results = self.backend.run(*args)
        require(self.values is None)
        self.values = results[0]
        return results

    def match(self, size, edge, truth):
        import numpy as np
        from scripts.fire_lens_detect import decode
        w, h = size
        scale = edge / max(w, h)
        rw, rh = round(w * scale), round(h * scale)
        positions = decode(self.values, ((edge-rw)//2, (edge-rh)//2, rw, rh))
        self.values = None
        hits = np.zeros(len(positions), dtype=bool)
        for target in truth:
            lo = np.maximum(positions[:, :2], target[:2])
            hi = np.minimum(positions[:, 2:4], target[2:])
            overlap = np.maximum(0, hi-lo).prod(axis=1)
            area = (positions[:, 2:4]-positions[:, :2]).prod(axis=1)
            ref = (target[2]-target[0])*(target[3]-target[1])
            hits |= overlap >= .5*(area + ref - overlap)
        if not hits.any():
            return None
        rank = np.argsort(-positions[:, 4], kind='stable')
        i = int(np.flatnonzero(hits[rank])[0])
        return dict(rank=i+1, score=float(positions[rank[i], 4]))


def aligned(box, truth):
    return bool(box and any(_aligned(box, b, .50) for b in truth))


def inspect(detector, raw, row):
    from PIL import Image
    from generic_agents.fire_inference_worker import _score
    from generic_agents.fire_visibility import inspect_frames

    with Image.open(BytesIO(raw)) as image:
        size = image.size
    frames = [(datetime.fromtimestamp(row['stamp'], timezone.utc), raw)]
    context = dict(scope_id='archive', source_id=row['group'], view_id=row['group'], threshold=.5)
    result, = inspect_frames(_score(detector, frames, context), frames)
    require(result['secondary_score'] is not None)
    truth = row['truth']
    cue = location(result, .5)
    if (not cue and result['category'] == 'weak' and result['visibility'] == 'detail'
            and result.get('observation_issue') in (None, 'single_frame') and not result.get('signal_missing')):
        cue = review_cue(dict(result, threshold=.5))
    out = dict(size=size, category=result['category'], alarm=result['alarm'],
               cue=bool(cue), located=aligned(cue, truth), digest=checksum(raw))
    for name, key, box in [('primary', 'smoke_probability', 'box'),
                           ('secondary', 'secondary_score', 'secondary_box')]:
        head = getattr(detector, name)
        out[name] = dict(match=head.model.match(size, head.size, truth),
                         peak=result[key], correct=aligned(result[box], truth))
    return out


def summarize(items, methods=('original','gateway')):
    results = {}
    for name in methods:
        cases = [item[name] for item in items]
        def count(predicate):
            hits = [r for r in items if predicate(r[name])]
            return [len(hits), len({r['group'] for r in hits})]
        def has_match(case, rank, score):
            return any(m and m['rank'] <= rank and m['score'] >= score
                       for m in (case['primary']['match'], case['secondary']['match']))
        results[name] = dict(
            photos=len(cases), groups=len({r['group'] for r in items}),
            alarm=count(lambda r:r['alarm']), offered=count(lambda r:r['cue']),
            located=count(lambda r:r['located']),
            best=count(lambda r:r['primary']['correct'] or r['secondary']['correct']),
            above_floor=count(lambda r:any(r[k]['correct'] and r[k]['peak'] >= threshold
                                           for k, threshold in [('primary', .2), ('secondary', .5)])),
            **{label:count(lambda r:has_match(r, rank, score)) for label, rank, score in
               [('all', 100000, 0), ('pool', 512, 0), ('pool_05', 512, .05), ('pool_20', 512, .2)]})
    return results


def variants(source):
    """Hold the RGB decoder constant, vary only thumbnailing and re-encoding."""
    original = source.convert('RGB')
    reduced = original.copy()
    reduced.thumbnail((1280, 720))
    for name, image in [('native', original), ('resize', reduced)]:
        for fmt in ['PNG', 'JPEG']:
            stream = BytesIO()
            if fmt == 'JPEG':
                image.save(stream, format=fmt, quality=72, optimize=False)
            else:
                image.save(stream, format=fmt, compress_level=1)
            yield name + '_' + fmt.lower(), stream.getvalue()


def run(root, dest, plan_pin, truth_pin, isolate=False):
    from PIL import Image, __version__
    from generic_agents.fire_compute import load_detector
    from generic_agents.instance_live_video_runner import picture
    folder = root/'连续视频/网关逐帧复核/stills'
    plan, selected = points(folder, plan_pin, root/'告警时刻复核/frames.json', truth_pin)
    require(plan['pillow'] == __version__)
    detector = load_detector(plan['provider'])
    for det, weight in [(detector.primary, PRIMARY), (detector.secondary, SECONDARY)]:
        require(det.digest == weight)
        det.model = Head(det.model)
    items = []
    methods = ('native_png', 'native_jpeg', 'resize_png', 'gateway') if isolate else ('original', 'gateway')
    for filename, row, archived in selected:
        raw = _read(root, dict(file=filename, sha256=row['key']))
        with Image.open(BytesIO(raw)) as image:
            jpeg = picture(SimpleNamespace(width=image.width, height=image.height,
                                          to_image=lambda:image.convert('RGB')))
        require(checksum(jpeg) == archived['jpeg'])
        gateway = inspect(detector, jpeg, row)
        for name in ('primary', 'secondary'):
            require(abs(gateway[name]['peak'] - archived[name]) < 1e-4)
        item = dict(group=row['group'], part=row['part'], t=row['t'], key=row['key'], gateway=gateway)
        if isolate:
            with Image.open(BytesIO(raw)) as image:
                for name, data in variants(image):
                    if name=='resize_jpeg':
                        require(data==jpeg)
                    else:
                        item[name] = inspect(detector, data, row)
        else:
            item['original'] = inspect(detector, raw, row)
        items.append(item)
        if len(items) % 10 == 0:
            print(len(items), flush=True)
    report = dict(first=summarize([r for r in items if r['t'] < 60], methods), inclusive=summarize(items, methods))
    save(dest, dict(plan=plan_pin, annotations=truth_pin, rows=items, report=report))
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--sealed', required=True)
    parser.add_argument('--annotations', required=True)
    parser.add_argument('--isolate-encoding', action='store_true')
    args = parser.parse_args()
    run(args.root.resolve(), args.dest, args.sealed, args.annotations, args.isolate_encoding)
