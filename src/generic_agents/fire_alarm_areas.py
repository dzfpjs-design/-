"""Optional image-space guidance for the original automatic alarm photo only."""
from sqlalchemy import select

from .contracts import digest
from .fire_watch_focus import auxiliary, compact
from .models import Audit, Observation
from .smoke_sequence import _box
from .observation_integrity import CHECK_ERRORS


def distinct(a, b):
    # Nearby or overlapping boxes may describe the same plume at different scales.
    if not a or not b:
        return False
    gap_x = max(a[0]-b[2], b[0]-a[2])
    gap_y = max(a[1]-b[3], b[1]-a[3])
    return max(gap_x, gap_y) >= .04 - 1e-12  # e.g. .47 - .43


def _binding(watch, grant, signal, photo, sha, regions):
    from .fire_notice import marker
    return digest(['alarm-photo-areas-v1', marker(watch, grant), signal, photo, sha, regions])


def _primary(category, value):
    if category == 'alert':
        return compact(value)
    # When a burst contains multiple alarms, show the part of the picture
    # behind each wide alarm. A nearly full-frame box is not useful guidance.
    box = _box(value)
    if category == 'broad' and box and .15 <= (box[2]-box[0])*(box[3]-box[1]) <= .5:
        return list(box)


def capture(watch, grant, signal, photo, result, stamp, *, multiple=False):
    """Bind only the same exposure that was published. Never change the verdict."""
    from .fire_sampling import hide_suggestions
    if (result.get('alarm') is not True or (not multiple and result.get('category') != 'alert')
            or result.get('signal_missing') or result.get('view_changed')
            or ('visibility' in result and result['visibility'] != 'detail')
            or result.get('observation_issue') in ('stale', 'frozen', 'low_detail')
            or ('adjacent' in result and result.get('view_stable') is not True)
            or watch.data.get('requested') or hide_suggestions(watch, stamp)):
        return {}
    category = result.get('category')
    primary = _primary(category, result.get('box'))
    if not primary or primary != _primary(category, result.get('follow_up_box')):
        return {}
    other = (auxiliary(result.get('secondary_score'), result.get('secondary_box'), grant.data['threshold'])
             if category == 'alert' else None)
    regions = [primary, other] if distinct(primary, other) else [primary]
    return dict(alarm_areas=regions,
                alarm_areas_key=_binding(watch, grant, signal, photo.id, photo.sha256, regions))


def checked(watch, grant, signal, photo, video):
    areas = video.get('alarm_areas')
    category = video.get('category')
    if (not isinstance(areas, list) or len(areas) not in (1, 2) or not _primary(category, areas[0])
            or areas[0] != _primary(category, video.get('box')) or (category == 'broad' and len(areas) != 1)
            or video.get('signal_missing') or video.get('view_changed')
            or video.get('alarm_grant') != grant.id or video.get('watch') != watch.id
            or video.get('alarm_areas_key') != _binding(watch, grant, signal, photo['image'], photo['sha'], areas)):
        return []
    result = [dict(kind='primary', box=areas[0])]
    if len(areas) == 2:
        other = auxiliary(video.get('secondary'), areas[1], grant.data['threshold'])
        if not distinct(areas[0], other):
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
