"""Retrospective proposal ranking. Never submits alerts or changes runtime thresholds."""
from datetime import datetime, timezone

from generic_agents.smoke_detector import _judge, _decode
from generic_agents.smoke_fixed_view import camera_view, comparable_views
from generic_agents.smoke_sequence import SmokeFrame
from scripts.fire_localization import overlap
from scripts.fire_candidates_extract import read
from scripts.fire_bench import _read


def area(box):
    return (box[2]-box[0]) * (box[3]-box[1])


def distinct(proposals):
    boxes = []
    for score, box in sorted(proposals, key=lambda p: -p[0]):
        if all(overlap(box, other) < .45 for other in boxes):
            boxes.append(box)
            if len(boxes) == 3:
                break
    return boxes


def extras(fields, previous, delta):
    """An overlapping crop is a second scale, never a second time or camera."""
    import numpy as np
    result = []
    eligible = [(score, box, k) for k, field in enumerate(fields) for score, box in field
                if score >= .015 and area(box) <= .06 and box[1] > .02 and box[3] < .97]
    for score, box, k in eligible:
        if score >= .50:
            result.append((score, box))
            continue
        if delta is None:
            continue
        old = [(strength, overlap(box, prior)) for strength, prior in previous if strength >= .015]
        if any(iou >= .65 and strength >= score-.12 for strength, iou in old):
            continue
        height, width = delta.shape
        l,t,r,b = box
        region = delta[int(t*height):int(b*height)+1, int(l*width):int(r*width)+1]
        changed = np.percentile(region, 90)
        repeated = any(iou >= .27 and iou < .9 for _, iou in old)
        supported = any((k == 1) != (source == 1) and overlap(other, box) >= .35
                        for _, other, source in eligible)
        if ((score >= .30 and changed >= 2)
                or (score >= .035 and changed >= 4 and (repeated or supported))):
            result.append((score, box))
    return result


def predict(raw, cache, stamp, scope, site, view, history):
    import cv2
    import numpy as np
    image = _decode(raw)
    fields = cache['detections']
    if len(fields) != 8 or list(image.shape[1::-1]) != cache['size']:
        raise ValueError('Unexpected detector fields')
    (p, box), (s, second) = [(hits or [(0., None)])[0] for hits in fields[:2]]
    obs = SmokeFrame(scope, site, view, cache['sha'], datetime.fromtimestamp(stamp, timezone.utc),
                     p, box, s, second)
    scene = camera_view(obs, image)
    compatible = comparable_views(scene, [v[0] for v in history])
    judge = _judge(obs, tuple(v.observation for v in compatible), .5)
    base = [judge['follow_up_box']] if judge['follow_up'] and judge['follow_up_box'] else []
    primary = [box] if p >= .5 else []
    secondary = [second] if s >= .5 else []
    tiles = [(v, b) for field in fields[2:] for v, b in field[:1] if v >= .5 and area(b)<=.06]
    crop = [max(tiles)[1]] if tiles else []
    high = [(v,b) for field in fields for v,b in field if v >= .5 and area(b)<=.06]
    grey = cv2.GaussianBlur(cv2.resize(cv2.cvtColor(image,cv2.COLOR_BGR2GRAY),
                                       (960,640)),(9,9),1.75).astype(np.float32)
    prior, delta = [], None
    if compatible:
        _, old, prior = next(item for item in history if item[0] is compatible[0])
        change = grey-old
        delta = np.abs(change - np.median(change))
    ranked = extras(fields,prior,delta)
    history.append((scene,grey,[item for field in fields for item in field]))
    del history[:-6]
    keep = [(2., candidate) for candidate in base]
    return dict(primary=primary, secondary=secondary, review=base, crop=crop,
                review_crop=base+crop, multi=distinct(keep+high),
                temporal=distinct(keep+ranked))
