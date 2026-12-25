"""A second fixed-view witness when moving objects monopolize ORB matches.

Only within a bound read. Compare signed edge locations in fixed cells away
from the frame border. Never align to a new image or adapt a locked reference.
"""
from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import sha256


def _signature(jpeg):
    import cv2
    import numpy as np

    gray = cv2.imdecode(np.frombuffer(jpeg, np.uint8),
                        cv2.IMREAD_REDUCED_GRAYSCALE_2 | cv2.IMREAD_IGNORE_ORIENTATION)
    crop = cv2.resize(gray, (192, 128), interpolation=cv2.INTER_AREA)[16:-16, 16:-16]
    z = crop.astype(np.int16)
    dx = np.pad(z[1:-1, 2:] - z[1:-1, :-2], 1)
    dy = np.pad(z[2:, 1:-1] - z[:-2, 1:-1], 1)
    edges = np.stack((dx, -dx, dy, -dy), axis=-1) > 12
    return edges.reshape(6, 16, 10, 16, 4).transpose(0, 2, 1, 3, 4).reshape(60, 256, 4)


def _pack(edges):
    import numpy as np

    return b64encode(np.packbits(edges).tobytes()).decode('ascii')


def _read(text):
    import numpy as np

    if not isinstance(text, str) or len(text) != 10240:
        raise ValueError('Invalid fixed edge reference')
    raw = b64decode(text, validate=True)
    return np.unpackbits(np.frombuffer(raw, np.uint8)).reshape(60, 256, 4).view(bool)


def obstructed(before, now):
    """Reject a large blank area even with stationary peripheral landmarks."""
    return ((before >= 48) & (now < 12)).sum() >= 9


def _matching(base, current):
    import numpy as np

    # Require strong overlap in *both* directions. Forbid a large blank
    # obstruction even if stationary edges remain along the periphery.
    before, now = base.sum((1, 2)), current.sum((1, 2))
    if obstructed(before, now):
        return np.zeros(60, dtype=bool)
    common = (base & current).sum(1)
    dice = 2 * common.sum(1) / np.maximum(1, before + now)
    return (dice > .76) & (common[:, :2].sum(1) >= 14) & (common[:, 2:].sum(1) >= 14)


def _distributed(mask):
    import numpy as np

    y, x = np.nonzero(mask.reshape(6, 10))
    return (len(x) >= 8 and len(set(x)) >= 4 and len(set(y)) >= 3
            and x.max() - x.min() >= 5 and y.max() - y.min() >= 2)


def seed(prior, now, jpeg):
    import numpy as np

    current = _signature(jpeg)
    digest = sha256(current.tobytes()).hexdigest()
    if prior and digest not in prior['seen']:
        # Only landmarks common to the entire initialization run qualify.
        common = _matching(_read(prior['base']), current) & np.asarray(prior['common'], bool)
        if _distributed(common):
            elapsed = (now - datetime.fromisoformat(prior['since'])).total_seconds()
            if elapsed >= .75 and len(prior['seen']) >= 3:
                return dict(locked=prior['base'], common=common.tolist(),
                            recent=prior['seen'][-2:] + [digest])
            if len(prior['seen']) < 16:
                return dict(prior, seen=prior['seen'] + [digest], common=common.tolist())
    mask = _matching(current, current)
    if _distributed(mask):
        return dict(base=_pack(current), common=mask.tolist(), since=now.isoformat(), seen=[digest])


def compare(state, jpeg):
    """Do not count a changing timestamp or a short replay as a return."""
    import numpy as np

    current = _signature(jpeg)
    digest = sha256(current.tobytes()).hexdigest()
    common = np.asarray(state['common'])
    if common.shape != (60,) or common.dtype != bool or not _distributed(common):
        raise ValueError('Invalid fixed edge mask')
    base = _read(state['locked'])
    if digest in state['recent']:
        return None
    # A fast four-frame loop can span the entire return interval.
    # Keep the same bounded replay window as feature-based recovery.
    window = 32 if state.get('lost') else 3
    state['recent'] = (state['recent'] + [digest])[-window:]
    retained = _matching(base, current) & common
    if state.get('lost') and _distributed(retained):
        # Different subsets of the original landmarks on alternating frames
        # cannot jointly demonstrate that the same area stayed visible.
        previous = state.get('return_mask')
        if previous is not None:
            shared = retained & np.asarray(previous, bool)
            if _distributed(shared):
                retained = shared
            else:
                state.pop('transition', None)
        state['return_mask'] = retained.tolist()
    return _distributed(retained)
