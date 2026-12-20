"""Offline review of projected image locations, never physical fire identity."""
import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import cv2
import numpy as np


# Only previously opened camera inputs. Do not discover clips by walking a corpus.
FIRE = "15092aca27c35bb6c9d6e956d3fb669b08170ee9abd94e3824f13929a59ade5b"
CLOCK = "2e37233275543cca157e48373c2a25bdc53a9f4d6b85edb83ebf24a75ac8ac91"
CONTROL = "f5e54d49960526e8954e6aace2dd990db230fd3b7fa3090d40050ba958b132f8"
LOOP = "351bca1b010759fdc5cc9490f1e516a46ff2acf431698124eda77d85f34e5aa5"


def checked(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("Source changed")
    return data


@dataclass
class View:
    source: str
    index: int
    tick: int
    digest: str
    shape: tuple
    box: object
    points: np.ndarray
    descriptors: object
    usable: float


def corners(x, y, w, h):
    return np.float32([[x, y], [w, y], [w, h], [x, h]])


def features(source, index, tick, raw, box, other=None):
    gray = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
    if gray is None:
        raise ValueError("Invalid image")
    h, w = gray.shape
    mask = np.uint8(gray > 10)*255
    # Exclude time overlays, padding, all detector windows and descriptor support near their edges.
    mask[:h//10] = mask[-8:] = 0
    mask[:, :8] = mask[:, -8:] = 0
    for region in (box, other):
        if region is None:
            continue
        x, y, right, bottom = region
        if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
            raise ValueError("Invalid window")
        mask[max(0, int(y*h)-6):int(bottom*h)+7, max(0, int(x*w)-6):int(right*w)+7] = 0
    distance = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    keys, desc = cv2.SIFT_create(nfeatures=1800, contrastThreshold=.02).detectAndCompute(gray, mask)
    keep = [i for i, k in enumerate(keys) if distance[round(k.pt[1]), round(k.pt[0])] > 6*k.size]
    return View(source, index, tick, sha256(raw).hexdigest(), (w, h), box,
                np.float32([keys[i].pt for i in keep]), desc[keep] if keep else None,
                round(np.count_nonzero(mask)/mask.size, 4))


def project(matrix, points):
    homog = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    if not np.isfinite(homog).all() or min(homog[:, 2]) <= 1e-6:
        return None
    return np.float32(homog[:, :2]/homog[:, 2:])


def _nearest(a, b):
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(a, b, k=2)
    return {m.queryIdx:m.trainIdx for m, n in matches if m.distance < .75*n.distance}


def register(a, b):
    """An independently verified background warp. Report abstentions as well as successes."""
    stats = dict(start=a.index, end=b.index)
    if min(len(a.points), len(b.points)) < 20:
        return None, dict(stats, reason="few_background_points")
    fwd, rev = _nearest(a.descriptors, b.descriptors), _nearest(b.descriptors, a.descriptors)
    matches = [(i, j) for i, j in fwd.items() if rev.get(j) == i]
    stats["matches"] = len(matches)
    if len(matches) < 20:
        return None, dict(stats, reason="few_mutual_matches")
    i, j = np.array(matches).T
    x, y = a.points[i], b.points[j]
    matrix, mask = cv2.findHomography(x, y, cv2.RANSAC, 2.5)
    if matrix is None or mask is None or abs(np.linalg.det(matrix)) < 1e-8:
        return None, dict(stats, reason="degenerate")
    front, back = project(matrix, x), project(np.linalg.inv(matrix), y)
    if front is None or back is None:
        return None, dict(stats, reason="unstable_projection")
    valid = ((mask.ravel() == 1) & (np.linalg.norm(front-y, axis=1) <= 2.5)
             & (np.linalg.norm(back-x, axis=1) <= 2.5))
    stats['inliers'] = int(valid.sum())
    if stats['inliers'] < max(20, .6*len(x)):
        return None, dict(stats, reason="poor_consensus")
    w, h = a.shape
    area = min(cv2.contourArea(cv2.convexHull(pts[valid])) for pts in (x,y))/(w*h)
    stats["coverage"] = round(area, 4)
    if area < .10 or any(np.min(np.ptp(pts[valid], axis=0)/[w,h]) < .25 for pts in (x,y)):
        return None, dict(stats, reason="clustered_support")
    stats['motion_q90_px'] = round(float(np.quantile(np.linalg.norm(x[valid]-y[valid], axis=1), .90)), 3)
    frame = corners(0, 0, w, h)
    warped = project(matrix, frame)
    if (warped is None or not cv2.isContourConvex(warped)
            or not .65 <= cv2.contourArea(warped, oriented=True)/(w*h) <= 1.5
            or cv2.intersectConvexConvex(warped, frame)[0] < .60*w*h):
        return None, dict(stats, reason="view_change")
    return matrix, dict(stats, reason="consistent")


def location(a, b, matrix):
    if a.box is None or b.box is None:
        return None
    scale = np.float32(a.shape)
    source, target = corners(*a.box)*scale, corners(*b.box)*scale
    if max(map(cv2.contourArea, [source, target])) >= .15*np.prod(scale):
        return None
    predicted = project(matrix, source)
    if predicted is None or not cv2.isContourConvex(predicted):
        return None
    hit = max(0., cv2.intersectConvexConvex(predicted, target)[0])
    return hit / (cv2.contourArea(predicted)+cv2.contourArea(target)-hit)


def ordered(indices, ticks, max_gap):
    return (len(indices) == len(ticks) and len(indices) >= 2
            and all(i < j for i,j in zip(indices, indices[1:]))
            and all(0 < t1-t0 <= max_gap for t0,t1 in zip(ticks, ticks[1:])))


def classify(views, direct, steps):
    chain = np.eye(3)
    overlaps = []
    for a, b, step in zip(views[:-1], views[1:], steps):
        chain = step @ chain
        overlaps.extend((location(a,b,step), location(views[0],b,chain)))
    overlap = location(views[0], views[-1], direct)
    if overlap is None or None in overlaps:
        return dict(position="unresolved", reason="missing_or_wide_window")
    if min([overlap, *overlaps]) >= .5:
        state = "consistent_image_location"
    elif overlap <= .05 and overlaps[-1] <= .05:
        state = "separated_image_locations"
    else:
        state = "unresolved"
    return dict(position=state, endpoint_iou=round(overlap,4))


def compare(views, max_gap):
    def stop(reason):
        return dict(position="unresolved", reason=reason)
    if len(views) < 3 or len({v.source for v in views}) != 1 or len({v.shape for v in views}) != 1:
        return stop("incompatible_sequence")
    links = list(zip(views, views[1:]))
    if not ordered([v.index for v in views], [v.tick for v in views], max_gap):
        return stop("clock_break")
    if len({v.digest for v in views}) != len(views):
        return stop("repeated_image")
    direct, stats = register(views[0], views[-1])
    steps = [register(a,b) for a,b in links]
    counts = Counter(row['reason'] for _,row in steps)
    result = dict(first=views[0].index, last=views[-1].index, duration_ms=views[-1].tick-views[0].tick,
                  direct=stats, hops=len(links), steps=dict(counts),
                  usable_fraction=[min(v.usable for v in views), max(v.usable for v in views)])
    # Uncorrected distance is logged for review only. A distant endpoint
    # cannot overrule a background that failed registration.
    boxes = [v.box for v in (views[0], views[-1])]
    if all(box is not None for box in boxes):
        centers = [np.mean(np.reshape(box, (2,2)), axis=0) for box in boxes]
        result['unregistered_center_gap_fraction'] = round(float(np.linalg.norm(centers[0]-centers[1])), 4)
    if direct is None or counts['consistent'] != len(links):
        return dict(result, **stop("background_unverified"))
    # Compare a distinct fixed-camera hypothesis without relaxing the
    # projective check. This baseline does not override a rejected warp.
    motion = max([stats['motion_q90_px']] + [row['motion_q90_px'] for _,row in steps])
    result['max_motion_q90_px'] = motion
    result['fixed'] = (classify(views, np.eye(3), [np.eye(3)]*len(links)) if motion <= 1.5
                       else stop("static_not_supported"))
    chain = np.eye(3)
    for step, _ in steps:
        chain = step @ chain
    frame = corners(0,0,*views[0].shape)
    x, y = project(direct, frame), project(chain, frame)
    if y is None:
        return dict(result, **stop("unstable_chain"))
    error = float(np.max(np.linalg.norm(x-y,axis=1)))
    result['corner_error_px'] = round(error, 3)
    if error > 6:
        return dict(result, **stop("drift"))
    return dict(result, **classify(views, direct, [step for step,_ in steps]))


def audit(root):
    cv2.setNumThreads(1)
    cv2.setRNGSeed(0)
    streams = root/"连续视频"/"网关逐帧复核"
    path = streams/"pos04"/"relay"
    source = json.loads(checked(path/"result.json", FIRE))
    samples = []
    for n in [*range(72,926,25),926]:
        row = source['rows'][n]
        if row['frame'] != n or row['pts'] != n:
            raise ValueError("Unexpected FIRESENSE sample")
        raw = checked(path/f'{n:06d}.jpg', row['jpeg'])
        samples.append(features('pos04', n, n*40, raw, row['box'],
                                row['secondary_box'] if row['secondary'] >= .5 else None))
    controls = root/"早期烟羽白化-1218"/"fog"/"20240723_stgo-w-mobo-c_Q6"
    times = json.loads(checked(root/"漏检与集中干扰-0113"/"clocks.json", CLOCK))['clips']['clear10']
    scores = json.loads(checked(controls/"baseline.json", CONTROL))['scores']
    cases = [(93,96), (158,160), (168,172), (172,176), (168,176)]
    control = {}
    for n in sorted({i for start,end in cases for i in range(start,end+1)}):
        frame, score = times[n], scores[n]
        if frame['i'] != n or frame['jpeg'] != score['watch']:
            raise ValueError("Unexpected GWFP sample")
        raw = checked(controls/f'{n}.jpg', frame['jpeg'])
        control[n] = features('clear10', n, frame['seconds']*1000, raw, score['cue'])
    # Clock discontinuity alone vetoes a comparison. Do not infer elapsed time
    # from the repeating sender or construct an artificial video pair.
    replay = json.loads(checked(streams/"pos03"/"relay"/"frames.json", LOOP))
    sequence = [replay[n] for n in (157,33)]
    if ordered([r['index'] for r in sequence], [r['pts'] for r in sequence], 1000):
        raise ValueError("Expected a source clock wrap")
    return dict(acceptance=False, field_evidence=False, auto_merge=False, identity_verified=False,
                opencv=cv2.__version__, inputs=dict(pos04=FIRE, clear10=CONTROL, clock=CLOCK, pos03=LOOP),
                pos04=compare(samples,1000),
                clear10=[compare([control[n] for n in range(i,j+1)], 65000) for i,j in cases],
                pos03=dict(position="unresolved", reason="clock_break", first=157, last=33))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    payload = json.dumps(audit(args.root), sort_keys=True, indent=2, allow_nan=False)
    with args.output.open("x", encoding="utf-8") as destination:
        destination.write(payload+"\n")
