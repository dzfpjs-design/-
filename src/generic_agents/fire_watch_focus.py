"""Optional image coordinates for the live operator. Never issue or suppress an alert."""
from .smoke_sequence import _aligned, _box, _unit


def auxiliary(score, box, threshold):
    """Use the same auxiliary confidence floor and broad-area limit as smoke triage."""
    if not (_unit(score) and _unit(threshold) and threshold > 0 and score >= max(.5, threshold)):
        return None
    return compact(box)


def compact(value):
    box = _box(value)
    if box and (box[2]-box[0])*(box[3]-box[1]) < .15:
        return list(box)


def review_cue(features):
    """An optional magnifier for an existing weak hint, never evidence of smoke."""
    p, s = features.get('smoke_probability'), features.get('secondary_score')
    if (features.get('threshold') != .5 or features.get('follow_up')
            or not (_unit(p) and .2 <= p < .5 and _unit(s) and .05 <= s < .5)):
        return None
    a, b = compact(features.get('box')), compact(features.get('secondary_box'))
    if a and b and _aligned(a, b, .25):
        return a if p >= s else b


def location(result, threshold, temporal=None):
    if (result.get('visibility')!='detail' or result.get('signal_missing')
            or result.get('observation_issue') in ('frozen','stale','low_detail')):
        return None
    if result.get('alarm') or result.get('follow_up'):
        return compact(result.get('follow_up_box'))
    if temporal:
        return compact(temporal.get('box'))
    if result.get('category')=='weak' and not result.get('learned'):
        return auxiliary(result.get('secondary_score'),result.get('secondary_box'),threshold)


def weak_detail(result, threshold):
    """Classify isolated weak photos only. Never promote a score to a smoke alarm."""
    if (threshold != .5 or result.get('category') != 'weak' or result.get('alarm')
            or result.get('follow_up') or result.get('learned') or result.get('temporal_review')
            or result.get('support_count', 0) >= 2 or result.get('signal_missing')
            or result.get('view_changed') or result.get('comparison_failed')):
        return None
    if result.get('visibility') == 'limited':
        return 'obscured'
    if (result.get('visibility') != 'detail'
            or result.get('observation_issue') not in (None, 'single_frame')):
        return None
    p, s = result.get('smoke_probability'), result.get('secondary_score')
    if not (_unit(p) and p < threshold and _unit(s)):
        return None
    if location(result, threshold) or review_cue(dict(result, threshold=threshold)):
        return 'localized'
    boxes = [_box(result.get(k)) for k, hit in (('box', p >= .2), ('secondary_box', s >= .5)) if hit]
    if boxes and all(box and not compact(box) for box in boxes):
        return 'wide'
    return None


def separate_detail(prior, current):
    """Allow one closer look, never a claim of two independent fires.

    The old primary region and new auxiliary region must have at least
    a full smaller box of empty space between them along one axis.
    """
    a,b = compact(prior.get('box')),compact(current.get('secondary_box'))
    if (not a or not b or prior.get('threshold')!=.5 or prior.get('follow_up') is not False
            or not all(_unit(r.get(k)) for r in (prior,current)
                       for k in ('smoke_probability','secondary_score'))
            or not .2<=prior['smoke_probability']<.5 or prior['secondary_score']>=.5
            or current['smoke_probability']>=.2 or current['secondary_score']<.5
            or weak_detail(current,.5)!='localized'
            or max(box[j+2]-box[j] for box in (a,b) for j in (0,1))>.15):
        return False
    return any(max(a[j]-b[j+2],b[j]-a[j+2]) >= min(a[j+2]-a[j],b[j+2]-b[j])
               for j in (0,1))


def comparable(a,b):
    """Two different pending photos, one watch, nearby times and overlapping image regions."""
    if a is None or b is None or a.scope!=b.scope or a.workspace_id!=b.workspace_id:
        return False
    newer,older = a.data.get('focus'),b.data.get('focus')
    if not newer or not older:
        return False
    x,y = compact(newer.get('box')),compact(older.get('box'))
    return bool(x and y and newer.get('watch') and newer['watch']==older.get('watch')
                and a.data['sha']!=b.data['sha'] and a.label is None and b.label is None
                and 2 <= (a.observed-b.observed).total_seconds() <= 1800
                and _aligned(x,y,.5))
