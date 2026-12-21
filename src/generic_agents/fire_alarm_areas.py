"""Optional image-space guidance for the original automatic alarm photo only."""
from sqlalchemy import select

from .contracts import digest
from .fire_watch_focus import auxiliary, compact
from .fire_visibility import breaks_view
from .models import Audit, Observation
from .smoke_sequence import _box
from .smoke_regions import confirmed, distinct
from .observation_integrity import CHECK_ERRORS


def _binding(watch, grant, signal, photo, sha, regions, extras):
    from .fire_notice import marker
    if extras:
        return digest(['alarm-photo-areas-v2', marker(watch, grant), signal, photo, sha, regions, extras])
    return digest(['alarm-photo-areas-v1', marker(watch, grant), signal, photo, sha, regions])


def _primary(category, value):
    if category == 'alert':
        return compact(value)
    # For a burst or single-sample sequence, show the part of the picture
    # behind each wide alarm. A nearly full-frame box is not useful guidance.
    box = _box(value)
    if category == 'broad' and box and .15 <= (box[2]-box[0])*(box[3]-box[1]) <= .5:
        return list(box)


def _eligible(watch, result, stamp, *, multiple=False):
    from .fire_sampling import hide_suggestions
    if (result.get('alarm') is not True
            or result.get('signal_missing') or breaks_view(result)
            or ('visibility' in result and result['visibility'] != 'detail')
            or result.get('observation_issue') in ('stale', 'frozen', 'low_detail')
            or ('adjacent' in result and result.get('view_stable') is not True)
            or (watch.data.get('requested') and not multiple) or hide_suggestions(watch, stamp)):
        return None
    category = result.get('category')
    primary = _primary(category, result.get('box'))
    if not primary or primary != _primary(category, result.get('follow_up_box')):
        return None
    return primary


def same_photo(watch, grant, result, stamp):
    if not result.get('other_primary') or result.get('category') != 'alert':
        return []
    primary = _eligible(watch, result, stamp)
    return confirmed(primary, result.get('smoke_probability'), grant.data['threshold'], result['other_primary'])


def capture(watch, grant, signal, photo, result, stamp, *, multiple=False, single=False):
    """Bind only the same exposure that was published. Never change the verdict."""
    category = result.get('category')
    # On an explicit camera check, identify each independently delivered
    # primary alarm. Keep additional suggestions hidden on requested images.
    primary = _eligible(watch, result, stamp, multiple=multiple)
    if not primary or (not (multiple or single) and category != 'alert'):
        return {}
    extras = same_photo(watch, grant, result, stamp)
    other = (auxiliary(result.get('secondary_score'), result.get('secondary_box'), grant.data['threshold'])
             if category == 'alert' and not watch.data.get('requested') else None)
    regions = [primary]
    if distinct(primary, other) and all(distinct(item['box'], other) for item in extras):
        regions.append(other)
    binding = _binding(watch, grant, signal, photo.id, photo.sha256, regions, extras)
    return dict(alarm_areas=regions, alarm_areas_key=binding, **({'other_primary':extras} if extras else {}))


def checked(watch, grant, signal, photo, video):
    areas = video.get('alarm_areas')
    category = video.get('category')
    extras = []
    if 'other_primary' in video:
        extras = confirmed(video.get('box'), 1, grant.data['threshold'], video.get('other_primary'))
        if not extras or category != 'alert':
            return []
    if (not isinstance(areas, list) or len(areas) not in (1, 2) or not _primary(category, areas[0])
            or areas[0] != _primary(category, video.get('box')) or (category == 'broad' and len(areas) != 1)
            or video.get('signal_missing') or video.get('view_changed')
            or video.get('alarm_grant') != grant.id or video.get('watch') != watch.id
            or video.get('alarm_areas_key') != _binding(watch, grant, signal, photo['image'], photo['sha'], areas, extras)):
        return []
    result = [dict(kind='primary', box=areas[0])]
    result.extend(dict(kind='primary', box=item['box']) for item in extras)
    if len(areas) == 2:
        other = auxiliary(video.get('secondary'), areas[1], grant.data['threshold'])
        if not all(distinct(item['box'], other) for item in result):
            return []
        result.append(dict(kind='secondary', box=other))
    return result


def display(db, p, app, item, photo):
    from .fire_notice import authenticated
    from .industry_observation import _grants
    from .industry_video import _row
    from .services import scoped

    if (item.get('source') != 'camera' or item.get('verdict') != 'alarm'
            or item.get('startup_mode') != 'automatic' or item.get('signal_missing')
            or item.get('view_changed') or photo.get('gateway_upload') or 'gateway_marker' in photo):
        return {}
    try:
        signal = item['observation_id']
        rows = list(db.scalars(select(Audit).filter_by(
            workspace_id=p.workspace_id, action='industry.video.frame', object_id=signal).limit(2)))
        if len(rows) != 1 or not rows[0].data.get('alarm_areas'):
            return {}
        grant = db.scalar(_grants(p, app).filter_by(id=item['grant_id'], bound=True))
        if not grant:
            return {}
        watch = _row(db, p, grant)
        if not watch or not watch.enabled or rows[0].actor_id != watch.actor_id:
            return {}
        regions = checked(watch, grant, signal, photo, rows[0].data)
        if not regions:
            return {}
        obs = scoped(db, Observation, signal, p)
        if authenticated(db, p, app, grant, obs, item):
            return dict(smoke_regions=regions)
    except CHECK_ERRORS + (AttributeError, OverflowError):
        pass
    return {}
