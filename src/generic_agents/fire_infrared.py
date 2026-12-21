"""Two native AHI windows, bound to the existing audited observation chain."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from .contracts import digest
from .fire_hsd import _pixel
from .fire_thermal import _valid
from .models import Observation
from .observation_integrity import CHECK_ERRORS

_PERIOD = timedelta(minutes=10)
_FIELDS = ('observed_at', 'observed13_at', 'quality', 'daylight', 'anomaly')


CENTER = 220


def event_cell(pixel, point):
    """Position on the native 21 by 21 image. None is unlocated, -1 is outside."""
    if not point:
        return None
    try:
        x, y = _pixel(point['lat'], point['lon'])
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return -1
    dx, dy = x-pixel[0], y-pixel[1]
    if max(abs(dx), abs(dy)) > 10:
        return -1
    return CENTER + dy*21 + dx


def retain(data, sample, point, result, slot, observation_id, receipt):
    """Persist only the newest two frames. The small digest stays on the receipt."""
    x, y = sample.pixel
    if (sample.satellite != 'Himawari-9' or sample.pixel != _pixel(point.latitude, point.longitude)
            or result['quality'] == 'missing' or not _valid(sample.grid.get((x, y)))):
        return []
    cells = (sample.grid.get((i, j)) for j in range(y-10, y+11) for i in range(x-10, x+11))
    frame = dict(observation_id=observation_id, slot=slot.isoformat(), pixel=[x, y],
                 observed_at=receipt['observed_at'], observed13_at=receipt['observed13_at'],
                 quality=result['quality'], daylight=result['daylight'], anomaly=result['anomaly'],
                 grid=[[round(a*100) for a in pair] if _valid(pair) else None for pair in cells])
    receipt['infrared_sha256'] = digest(frame)
    cache = data.get('images')
    if (isinstance(cache, list) and cache and isinstance(cache[0], dict)
            and cache[0].get('observation_id') == data.get('last')
            and cache[0].get('slot') == (slot-_PERIOD).isoformat()
            and cache[0].get('pixel') == frame['pixel']):
        return [frame, cache[0]]
    return [frame]


def _verified(db, grant, obs, frame):
    from .industry_himawari import proof
    receipt = proof(db, grant, obs)
    return (receipt and receipt.get('infrared_sha256') == digest(frame)
            and obs.id == frame['observation_id'] and receipt['satellite'] == 'Himawari-9'
            and receipt['slot'].astimezone(timezone.utc).isoformat() == frame['slot']
            and receipt['pixel'] == frame['pixel'] and receipt['observed_at'] == frame['observed_at']
            and receipt['observed13_at'] == frame['observed13_at'])


def _view(frame):
    return {key: frame[key] for key in _FIELDS} | dict(
        grid=[[a/100 for a in pair] if pair else None for pair in frame['grid']])


def _previous(db, p, grant, current, older):
    from .industry_observation import _reading
    if (not isinstance(older, dict) or older.get('pixel') != current['pixel']
            or older.get('slot') != (datetime.fromisoformat(current['slot'])-_PERIOD).isoformat()):
        return None
    obs = db.scalar(select(Observation).filter_by(workspace_id=p.workspace_id,
                    id=older['observation_id'], status='processed'))
    if (obs and _verified(db, grant, obs, older)
            and all(abs(datetime.fromisoformat(current[key])-datetime.fromisoformat(older[key])-_PERIOD)
                    <= timedelta(minutes=1) for key in ('observed_at', 'observed13_at'))
            and _reading(db, p, grant, obs, predecessor=True)):
        return _view(older)


def attach(db, p, grant, obs, cache, status, requested):
    """Called only after the latest observation passed normal processing and scope checks."""
    if not (isinstance(cache, list) and cache and isinstance(cache[0], dict)):
        return
    try:
        if not _verified(db, grant, obs, cache[0]):
            return
        status['infrared'] = obs.id
        if requested == obs.id:
            status['frames'] = dict(current=_view(cache[0]), previous=None)
            if len(cache) == 2:
                status['frames']['previous'] = _previous(db, p, grant, cache[0], cache[1])
    except CHECK_ERRORS + (AttributeError, OverflowError):
        # A bad cached image must never suppress a valid thermal reading.
        return
