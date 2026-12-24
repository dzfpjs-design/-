"""Loss of a fixed background inside one authorized camera segment.

Prefer the ORB features already computed for smoke triage. A warning means the
previous view cannot be verified, not that smoke, a pan or a fault is proven.
The reference is never updated to learn an obstruction as a new clear view.
"""
from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import sha256

from . import fire_fixed_edges


def _unpack(text):
    import numpy as np

    if not isinstance(text, str) or len(text) > 24000:
        raise ValueError('Invalid background reference')
    blob = b64decode(text, validate=True)
    if not 36 <= len(blob) <= 18000 or len(blob) % 36:
        raise ValueError('Invalid reference length')
    values = np.frombuffer(blob, np.uint8).reshape(-1, 36)
    points = np.ascontiguousarray(values[:, :4]).view('<u2').astype(np.float32)
    if (points[:, 0] >= 580).any() or (points[:, 1] >= 310).any():
        raise ValueError('Invalid point')
    return points, np.ascontiguousarray(values[:, 4:])


def _pack(points, descriptors):
    import numpy as np

    xy = np.rint(points).astype('<u2').view(np.uint8)
    return b64encode(np.concatenate([xy, descriptors], axis=1).tobytes()).decode('ascii')


def _distributed(points):
    if len(points) < 48:
        return False
    cells = {(int(x)//100, int(y)//78) for x,y in points}
    return (len(cells) >= 6 and len({x for x,_ in cells}) >= 3
            and len({y for _,y in cells}) >= 2)


def _matches(points, descriptors, view):
    import cv2

    if view.descriptors is None:
        return []
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(descriptors, view.descriptors)
    retained = []
    for m in matches:
        if m.distance <= 40:
            delta = points[m.queryIdx] - view.points[m.trainIdx]
            if delta @ delta <= 25:
                retained.append(m.queryIdx)
    return retained


def _edges(jpeg):
    """Coarse contrast distribution, not pixel values or colour."""
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8),
                         cv2.IMREAD_REDUCED_GRAYSCALE_2 | cv2.IMREAD_IGNORE_ORIENTATION)
    center = cv2.resize(image, (192, 128), interpolation=cv2.INTER_AREA)[8:-8,16:-16]
    blurred = cv2.GaussianBlur(center, (5,5), 1)
    gradient = cv2.magnitude(cv2.Sobel(blurred, cv2.CV_32F, 1, 0),
                             cv2.Sobel(blurred, cv2.CV_32F, 0, 1))
    cells = gradient.clip(0,255).reshape(14,8,20,8).mean(axis=(1,3))
    return np.rint(cells).astype(np.uint8).reshape(-1)


def _structure_remains(reference, jpeg):
    # Moving branches can replace most keypoints while the tree trunks and
    # landscape remain visible. Require both the pattern and actual contrast.
    import numpy as np

    if not isinstance(reference,str) or len(reference) != 376:
        raise ValueError('Invalid edge map')
    base = np.frombuffer(b64decode(reference, validate=True), np.uint8).astype(np.float32)
    if len(base) != 280:
        raise ValueError('Invalid edge map size')
    active = base > 30
    if active.sum() < 32:
        return False
    current = _edges(jpeg).astype(np.float32)
    if (current[active] >= .5*base[active]).mean() < .90:
        return False
    a, b = np.log1p(base), np.log1p(current)
    a -= a.mean()
    b -= b.mean()
    return (a @ b) > .90 * np.linalg.norm(a) * np.linalg.norm(b)


def _start(view, now, jpeg):
    if view.descriptors is not None and _distributed(view.points):
        return dict(features=_pack(view.points, view.descriptors), shape=list(view.shape),
                    edges=b64encode(_edges(jpeg).tobytes()).decode('ascii'),
                    last=view.pixels_sha256.hex(), count=1, since=now.isoformat())


def _step(state, view, row, now, jpeg):
    if not view or row.get('signal_missing') or row.get('observation_issue') == 'stale':
        return None
    detailed = row.get('visibility') == 'detail'
    if not state or list(view.shape) != state['shape']:
        return _start(view, now, jpeg) if detailed else None
    if view.pixels_sha256.hex() == state['last'] or row.get('observation_issue') == 'frozen':
        # A retransmission can neither confirm a pan nor prove a return.
        # Retain the uncertainty and require a new run of distinct images.
        if 'transition' in state:
            state['transition'] = [now.isoformat(), 0]
        state.pop('candidate', None)
        if 'locked' in state:
            row['view_check'] = 'unconfirmed'
        return state
    state['last'] = view.pixels_sha256.hex()
    if 'locked' in state:
        same = fire_fixed_edges.compare(state, jpeg)
        if same is None:
            if 'transition' in state:
                state['transition'] = [now.isoformat(), 0]
            row['view_check'] = 'unconfirmed'
            return state
        switching = (detailed and same) if state.get('lost') else not (detailed and same)
        return _transition(state, now, switching)
    points, desc = _unpack(state['features'])
    good = _matches(points, desc, view)
    if not state.get('ready'):
        if not detailed:
            return None
        if not _distributed(points[good]):
            return _start(view, now, jpeg)
        state['features'] = _pack(points[good], desc[good])
        state['count'] += 1
        age = (now - datetime.fromisoformat(state['since'])).total_seconds()
        if state['count'] >= 3 and age >= .5:
            state['ready'] = True
            state.pop('candidate', None)
        return state

    lost = state.get('lost', False)
    # Require sustained loss of almost all stable landmarks. Recovery needs
    # stronger evidence and a return to the original framing.
    if lost:
        switching = detailed and len(good) >= .25 * len(points)
    else:
        switching = (len(good) <= min(16, .12 * len(points))
                     and not (detailed and _structure_remains(state['edges'], jpeg)))
    return _transition(state, now, switching)


def _transition(state, now, switching):
    if switching:
        run = state.setdefault('transition', [now.isoformat(), 0])
        if not run[1]:
            run[0] = now.isoformat()
        run[1] += 1
        if run[1] >= 3 and (now - datetime.fromisoformat(run[0])).total_seconds() >= .5:
            state['lost'] = not state.get('lost', False)
            del state['transition']
    else:
        state.pop('transition', None)
    return state


def assess(frames, rows, incoming, prior, max_gap):
    """Caller has already bound prior to this scope, source, view, threshold and lease."""
    state = dict(prior['backdrop']) if prior.get('backdrop') else None
    if state and 'transition' in state:
        state['transition'] = list(state['transition'])
    last = datetime.fromisoformat(prior['at']) if prior else None
    waiting = datetime.fromisoformat(prior['checking_since']) if prior.get('checking_since') else None
    if waiting and (not last or waiting > last):
        raise ValueError('Invalid reference clock')
    affected = []
    for row, (now, jpeg) in zip(rows, frames, strict=True):
        if last is not None and not 0 < (now-last).total_seconds() <= max_gap:
            state = None
            waiting = None
        last = now
        view = incoming.get((sha256(jpeg).hexdigest(), now))
        # A moving foreground can leave abundant keypoints yet no repeated
        # matches. Only try another witness while still waiting for first lock.
        warm = (waiting and (now-waiting).total_seconds() >= 2
                and state and not state.get('ready') and view
                and state['shape'] == list(view.shape) and state['last'] != view.pixels_sha256.hex()
                and row.get('visibility') == 'detail' and not row.get('observation_issue'))
        candidate = state.get('candidate') if warm else None
        state = _step(state, view, row, now, jpeg)
        if warm and state and not state.get('ready'):
            grid = fire_fixed_edges.seed(candidate, now, jpeg)
            if grid and 'locked' in grid:
                state = dict(grid, ready=True, shape=state['shape'], last=state['last'])
            elif grid:
                state['candidate'] = grid
            else:
                state.pop('candidate', None)
        elif state:
            state.pop('candidate', None)
        # An unconfirmed pan cannot supply evidence of when smoke first appeared.
        if state and state.get('ready'):
            waiting = None
            if state.get('lost'):
                affected.append(row)
            elif state.get('transition'):
                # A possible departure is already unsafe for a location-specific
                # request. Keep the sustained loss rule for raising a view change.
                row['view_check'] = 'transition'
            elif not row.get('view_check'):
                row['view_stable'] = True
        elif (row.get('visibility') == 'detail' and not row.get('signal_missing')
              and row.get('observation_issue') not in ('stale', 'frozen')):
            # A smooth hillside may never provide enough distributed landmarks.
            # Count the wait even if _start keeps returning None or restarting.
            waiting = waiting or now
            row['view_check'] = 'checking' if (now-waiting).total_seconds() < 2 else 'unconfirmed'
        else:
            waiting = None
    return state, affected, waiting
