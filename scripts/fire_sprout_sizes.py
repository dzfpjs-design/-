"""Post-score breakdown of fixed smoke predictions by annotated original-pixel size.

One frame enters exactly one bucket using its largest annotated long side.
Within that bucket a prediction may match any annotated plume in the frame.
A camera group can contribute to several buckets, once per bucket per metric.
"""
from math import isfinite, ulp
from numbers import Real
from pathlib import Path

from scripts import fire_feature_maps as maps
from scripts.fire_auxiliary_score import join
from scripts.fire_event_timing import PARTS
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou
from scripts.fire_plume_metrics import _methods


def with_sizes(root, events):
    """Join the three pinned original-image manifests without using file names as identities."""
    refs = {}
    for part in PARTS:
        folder = Path(maps.FILES[part][0])
        for image in maps.manifest(Path(root), part):
            key = image['digest']
            require(key not in refs, 'Repeated original in camera manifests')
            refs[key] = (part,image['group'],image['stamp'],folder/image['file'],image['size'])
    result = []
    for r in events:
        ref = refs.pop(r['key'],None)
        require(ref is not None and ref[:4] == (r['part'],r['group'],r['stamp'],Path(r['file'])),
                'Unmatched original camera frame')
        require('size' not in r or r['size'] == ref[4], 'Changed original dimensions')
        result.append(dict(r,size=ref[4]))
    require(not refs, 'Incomplete event frame set')
    return result


def _valid(box):
    return (isinstance(box,(list,tuple)) and len(box)==4
            and all(isinstance(x,Real) and not isinstance(x,bool) and 0<=x<=1 for x in box)
            and box[0]<box[2] and box[1]<box[3])


def _bucket(row):
    size = row.get('size')
    require(isinstance(size,(list,tuple)) and len(size)==2 and all(type(d) is int and d>0 for d in size),
            'Missing original width/height. Use with_sizes(root, events) before evaluation.')
    w,h = size
    require(all(_valid(b) for b in row['truth']), 'Invalid annotation')
    length = max(max((x2-x1)*w,(y2-y1)*h) for x1,y1,x2,y2 in row['truth'])
    # Normalized endpoints can round slightly outward on subtraction. Keep
    # subpixel dimensions rather than rounding a 48.1 px annotation down.
    eps = 4*ulp(max(w,h))
    return 'le48' if length<=48+eps else 'gt48_le96' if length<=96+eps else 'gt96'


def _hits(rows, get_box):
    locations, centers = set(), set()
    matched = inside = 0
    for r in rows:
        box = get_box(r)
        if box is None:
            continue
        x,y = (box[0]+box[2])/2, (box[1]+box[3])/2
        if any(iou(box,b)>=.5 for b in r['truth']):
            matched += 1
            locations.add(r['group'])
        if any(l<=x<=right and top<=y<=bottom for l,top,right,bottom in r['truth']):
            inside += 1
            centers.add(r['group'])
    return dict(iou_frames=matched, iou_groups=len(locations), center_frames=inside, center_groups=len(centers))


def evaluate(events, predictions):
    """Report fixed bins on marked frames in [0,60] seconds. Images must carry size=[width,height]."""
    events = list(events)
    subset = {r['key']:predictions[r['key']] for r in events if r['key'] in predictions}
    methods = _methods(events,subset)
    bins = {'le48':[], 'gt48_le96':[], 'gt96':[]}
    for r in events:
        require(isinstance(r['t'],Real) and not isinstance(r['t'],bool) and isfinite(r['t']), 'Invalid time')
        if 0<=r['t']<=60 and r['truth']:
            require(r['base'] is None or _valid(r['base']), 'Invalid base prediction')
            bins[_bucket(r)].append(r)
    buckets = {}
    for name, rows in bins.items():
        combined = {method:_hits(rows,lambda r:r['base'] or subset[r['key']][method]) for method in methods}
        buckets[name] = dict(frames=len(rows),groups=len({r['group'] for r in rows}),
                             base=_hits(rows,lambda r:r['base']),combined=combined)
    return dict(frames=sum(len(rows) for rows in bins.values()),
                groups=len({r['group'] for rows in bins.values() for r in rows}),
                rule='Largest annotation long side in original pixels. le48 <=48, gt48_le96 (48,96], '
                     'gt96 >96. Group counts can overlap across bins. Matches use any box in the frame.',
                buckets=buckets)


def score(root,predictions):
    """Load verified dimensions after sealing predictions on the full replay set."""
    events,_ = join(Path(root))
    return evaluate(with_sizes(root,events),predictions)
