"""Admission of a closed watch frame to opt-in local review ranking.

Archived labels stay readable when the original capture cannot be attested.
A review decision never becomes a new camera observation.
"""
from datetime import timedelta
from types import SimpleNamespace

from .contracts import digest
from .fire_visibility import picture_issue
from .observation_integrity import CHECK_ERRORS


def learning_issue(result):
    """Respect archived issue codes and live visibility flags. Older records may have neither."""
    return result.get('picture_issue') or picture_issue(result)


def capture(db, p, watch, grant, obs, frame):
    """Validate a historical read against the permissions at capture, including weak frames."""
    from .fire_notice import marker
    from .industry_camera_reports import _ACTION
    from .industry_incidents import _frame_audit, _uncertain_view
    from .industry_observation import _reading, _excluded
    from .industry_video import consent_matches, valid_segment_batch
    from .models import VideoReadReservation
    from .services import scoped
    from .video_read_boundary import checked

    try:
        stamp = frame.observed
        features = frame.data['features']
        if (obs.id != frame.signal or obs.workspace_id != p.workspace_id or frame.workspace_id != p.workspace_id
                or obs.status != 'processed' or obs.observed_at != stamp or obs.entity_id != grant.entity_id
                or obs.source_id != grant.source_id or obs.data['extractor_id'] != grant.extractor_id
                or grant.data['source'] != 'camera' or grant.data['metric'] != 'smoke_probability'
                or not grant.enabled_at <= stamp <= obs.created_at <= stamp+timedelta(seconds=grant.data['max_age_seconds'])
                or features['models'] != watch.data['models'] or features['threshold'] != grant.data['threshold']
                or _excluded(obs.data['original_request']) or _excluded(frame.data)):
            return None
        actor = SimpleNamespace(workspace_id=p.workspace_id, user_id=watch.actor_id)
        source = _frame_audit(db, actor, obs.id, 'industry.video.frame')
        photo = _frame_audit(db, actor, obs.id, _ACTION)
        if (source['watch'] != watch.id or source['endpoint'] != watch.data['endpoint']
                or source['models'] != features['models'] or source['secondary'] != features['secondary_score']
                or source['review_features'] != digest(features)
                or source.get('signal_missing') or _uncertain_view(source)
                or any(learning_issue(item) for item in
                       (source, frame.data, features, frame.data.get('viewing', {})))
                or _excluded(source) or _excluded(photo) or photo.get('gateway_upload')
                or photo['app'] != grant.app_id or photo['release'] != grant.release_id
                or photo['image'] != frame.data['photo'] or photo['sha'] != frame.data['sha']
                or photo['input_hash'] != obs.data['input_hash']
                or obs.data['attributes']['smoke_probability'] != features['smoke_probability']):
            return None
        ticket = checked(scoped(db, VideoReadReservation, source['receipt'], p))
        receipt = ticket.data['receipt']
        request = receipt['request']
        seconds = request['seconds']
        continuous = bool(watch.data.get('continuous'))
        batch = source.get('segment_batch')
        if (ticket.channel_id != watch.channel_id or ticket.actor_id != watch.actor_id
                or ticket.source_key != source['endpoint'] or not ticket.request_key.startswith('watch:')
                # Both modes reserve a bounded clip. The read segment number
                # and the consent distinguish continuous from periodic watch.
                or request['mode'] != 'automatic' or request['kind'] != 'clip'
                or not consent_matches(watch, grant, receipt['authority'])
                or not ticket.created_at <= stamp < ticket.created_at+timedelta(seconds=seconds)
                or (continuous and not valid_segment_batch(watch, seconds, batch))
                or (not continuous and batch is not None)):
            return None
        reading = _reading(db, p, grant, obs, checking=True)
        if not reading or not reading['metric_ok'] or reading['startup_mode'] != 'automatic':
            return None
        # Below-threshold photos have verdict "unknown" by design. Do not
        # convert the absence of an alarm into a negative training label.
        if reading['verdict'] == 'alarm':
            if source.get('alarm_watch') != marker(watch,grant) or source.get('alarm_grant') != grant.id:
                return None
        elif source.get('alarm_watch') or source.get('alarm_grant'):
            return None
        return digest([obs.id, photo['image'], photo['sha'], photo['input_hash'], ticket.id,
                       source['review_features'], reading['invocation_id']])
    except CHECK_ERRORS+(AttributeError, OverflowError):
        return None
