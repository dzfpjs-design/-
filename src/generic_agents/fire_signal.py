"""Camera health transitions are independent of smoke inference and alarm delivery."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO

from PIL import Image

from .fire_visibility import breaks_view


def _picture(body):
    """Ignore changes in EXIF, peripheral clock overlays and JPEG packaging."""
    try:
        with Image.open(BytesIO(body), formats=('JPEG',)) as im:
            if im.width*im.height > 20_000_000:
                return None
            im.draft('L', (128, 80))
            view = im.convert('L').resize((128, 80)).crop((16, 10, 112, 70))
            return sha256(view.tobytes()).hexdigest()
    except Exception:
        return None


def _state(data):
    state = data.get('signal_outage')
    if not isinstance(state, dict):
        return {}
    try:
        start, last = (datetime.fromisoformat(state[k]) for k in ('since', 'last'))
        if start.tzinfo and last.tzinfo and start <= last:
            copy = dict(state)
            if 'first' in copy and not start <= datetime.fromisoformat(copy['first']) <= last:
                return dict(since=state['since'], last=state['last'], missing=True)
            return copy
    except (TypeError, ValueError, OverflowError, KeyError):
        pass
    return {}


def interrupted(data):
    """Keep the incident start but discard continuity after a read failure or expired lease."""
    data = dict(data, plume=None, alarm_interrupted=True)
    data.pop('repeat_track', None)
    data.pop('last_temporal', None)
    data.pop('referral_view', None)
    data.pop('poll_area', None)
    if state := _state(data):
        data['signal_outage'] = dict(since=state['since'], last=state['last'], missing=True)
    return data


def failed_read(data, stage, exc, at):
    """A decoder losing its feed is observable even if it delivered no JPEG."""
    data = interrupted(data)
    # A timer also kills the decoder at the end of its permit. Do not infer
    # a signal outage from an expired lease, a slow scorer or a denied read.
    until = data.get('stream_until')
    if (stage != 'capture' or not data.get('receipt')
            or type(until) not in (float, int) or not at.timestamp() < until
            or (type(exc), exc.args) not in (
                (EOFError, ('stream ended',)),
                (TimeoutError, ('Silent camera',)))):
        return data, []
    # The transaction clock records when loss was observed, never a guessed
    # timestamp for a frame. Preserve both the last image and its actual time.
    stamp = at.isoformat()
    state = _state(data)
    if state and at <= datetime.fromisoformat(state['last']):
        return data, []
    data['signal_outage'] = dict(since=state.get('since', stamp), last=stamp, missing=True)
    return data, [] if state else [('lost', {'since': stamp})]


def update(data, batch, results):
    """Require two different usable views within one recovery window."""
    state = _state(data)
    events = []
    for (at, body), result in zip(batch, results, strict=True):
        stamp = at.isoformat()
        if state and at <= datetime.fromisoformat(state['last']):
            continue
        if result.get('signal_missing'):
            if not state:
                events.append(('lost', {'since': stamp}))
            state = {'since': state.get('since', stamp), 'last': stamp, 'missing': True}
        elif state:
            valid = (not breaks_view(result) and result.get('visibility') == 'detail'
                     and result.get('observation_issue') not in ('frozen', 'stale', 'low_detail'))
            key = _picture(body) if valid else None
            state.update(last=stamp, missing=False)
            if not key:
                state.pop('first', None)
                state.pop('digest', None)
                continue
            seconds = (at-datetime.fromisoformat(state['first'])).total_seconds() if state.get('first') else None
            # Recovery reads are scheduled every ten seconds. Do not bridge long gaps.
            if seconds is None or seconds > 45 or not state.get('digest'):
                state.update(first=stamp, digest=key)
            elif key != state['digest'] and seconds >= 2:
                events.append(('restored', {'since': state['since'], 'confirmed': stamp}))
                state = {}
    if state:
        data['signal_outage'] = state
    else:
        data.pop('signal_outage', None)
    return events
