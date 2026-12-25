"""Give an existing wide camera hint context, without asserting a location or raising an alarm."""
from .fire_visibility import breaks_view, picture_issue
from .smoke_detector import _broad
from .smoke_sequence import _aligned, _box, _unit


def agrees(primary, secondary, box, other):
    """Both detectors describe a large region *in this one exposure*."""
    a, b = _box(box), _box(other)
    return bool(_unit(primary) and .30 <= primary < .50 and _unit(secondary) and secondary >= .50
                and _broad(a) and _broad(b) and _aligned(a,b,.40))


def peak(r):
    p = r.get('smoke_probability')
    return bool(_unit(p) and p >= .4 and agrees(p,r.get('secondary_score'),r.get('box'),r.get('secondary_box')))


def supported(rows, selected):
    """Do not prioritize a lone peak when a complete burst gives no other support."""
    if len(rows) < 3:
        return True
    return any(i != selected and r.get('usable',True) and r['jpeg'] != rows[selected]['jpeg']
               and agrees(r['primary'],r['secondary'],r['box'],r['secondary_box'])
               for i,r in enumerate(rows))


def highlight(batch, results, selected):
    """Check competing exposures before giving a stored photo a shortcut.

    Do not infer duration from this test. A decoder may deliver an isolated
    first photo with no usable PTS, or several buffered photos at once.
    """
    if not peak(results[selected]):
        return False
    if not 1 <= len(results) == len(batch) <= 5:
        return False
    return supported([dict(primary=r.get('smoke_probability'),secondary=r.get('secondary_score'),
                           box=r.get('box'),secondary_box=r.get('secondary_box'),jpeg=raw,
                           usable=r.get('visibility')=='detail' and not (
                               breaks_view(r) or picture_issue(r) or r.get('signal_missing')
                               or r.get('observation_issue') or r.get('alarm')))
                      for r,(_,raw) in zip(results,batch)],selected)


def measure(series, selected):
    """Rows have an image digest and a media offset in microseconds, in capture order."""
    if not 3 <= len(series) <= 5 or len({r['jpeg'] for r in series}) != len(series):
        return None
    if (not 0 <= selected < len(series) or not _unit(series[selected].get('primary'))
            or series[selected]['primary'] < .4):
        return None
    matches = []
    for i, r in enumerate(series):
        if (not _unit(r['primary']) or r['primary'] >= .5 or not _unit(r['secondary'])
                or type(r['us']) is not int or r['us'] < 0
                or i and not 0 < r['us']-series[i-1]['us'] <= 1_000_000):
            return None
        if agrees(r['primary'],r['secondary'],r['box'],r['secondary_box']):
            matches.append(i)
    if selected not in matches or len(matches) < 3:
        return None
    elapsed = series[matches[-1]]['us'] - series[matches[0]]['us']
    if 500_000 <= elapsed <= 2_000_000:
        return dict(count=len(matches), interval_ms=round(elapsed/1000))


def context(batch, results, selected):
    """One clean burst, one already selected photo. No cross-burst or repeated observations."""
    try:
        return _timed(batch, results, selected)
    except (IndexError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        # An optional annotation must never prevent the original observation.
        return None


def _timed(batch, results, selected):
    from hashlib import sha256

    clocks = getattr(batch, 'media', ())
    deliveries = getattr(batch, 'deliveries', ())
    if (len(batch) != len(results) or len(batch) != len(clocks) or len(batch) != len(deliveries)
            or not 3 <= len(batch) <= 5 or getattr(batch, 'cuts', None)
            or results[selected].get('category') != 'weak'):
        return None
    series = []
    for i, ((stamp, raw), r, (us, ordinal), delivered) in enumerate(zip(batch,results,clocks,deliveries)):
        if (breaks_view(r) or picture_issue(r) or r.get('visibility') != 'detail'
                or r.get('category') not in ('weak','insufficient')
                or any(r.get(k) for k in ('alarm','follow_up','signal_missing','adjacent','learned',
                                          'temporal_review','observation_issue','needs_observation'))
                or type(us) is not int or type(ordinal) is not int or ordinal < 1
                or delivered < stamp or (delivered-stamp).total_seconds() > .25):
            return None
        if i:
            if ordinal <= clocks[i-1][1] or stamp <= batch[i-1][0] or delivered < deliveries[i-1]:
                return None
            delta = us - clocks[0][0]
            for actual in (stamp-batch[0][0],delivered-deliveries[0]):
                if abs(actual.total_seconds()*1_000_000 - delta) > 250_000:
                    return None
        series.append(dict(primary=r.get('smoke_probability'), secondary=r.get('secondary_score'),
                           box=r.get('box'), secondary_box=r.get('secondary_box'), us=us,
                           jpeg=sha256(raw).hexdigest()))
    return measure(series,selected)
