"""Resolve only clock-verified, already saved camera hints. Never retain an extra photograph."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi import HTTPException

from . import fire_sampling
from .fire_notice import marker
from .fire_watch_focus import auxiliary, compact
from .industry_camera_reports import _ACTION, _photo
from .models import Observation, VideoReadReservation
from .services import scoped
from .smoke_detector import _judge
from .smoke_sequence import SmokeFrame
from .video_read_boundary import checked


def bind(frame, watch, grant, result):
    """Called only for an unassigned autonomous hint, before sealing its digest."""
    clock = result.get('media_clock')
    opening = (clock == {'pts_us':None, 'ordinal':1} and watch.data.get('segment_batch') == 0
               and result.get('category') == 'weak' and not result.get('follow_up'))
    if (grant is None or not watch.data.get('activation') or not watch.data.get('continuous')
            or not watch.data.get('receipt') or type(watch.data.get('segment_batch')) is not int
            or not isinstance(clock,dict) or (not opening and type(clock.get('pts_us')) is not int)
            or type(clock.get('ordinal')) is not int or result.get('learned')
            or result.get('visibility') != 'detail' or result.get('category') not in ('weak','persistent')
            or result.get('observation_issue') in ('low_detail','stale','frozen','auxiliary_unavailable')
            or any(result.get(k) for k in ('view_changed','signal_missing','comparison_failed','adjacent'))
            or fire_sampling.hide_suggestions(watch,frame.observed)):
        return
    # A decoder can omit the PTS on its first image. Permit a human to
    # locate this exact stored still, never use it as a temporal neighbor.
    field = 'opening_source' if opening else 'pair_source'
    frame.data[field] = dict(watch=marker(watch,grant),receipt=watch.data['receipt'],
                             batch=watch.data['segment_batch']+1,clock=dict(clock))


def _verified(db,p,watch,grant,frame):
    verified = _verified_original(db,p,watch,grant,frame)
    return verified[0] if verified else None


def _verified_original(db,p,watch,grant,frame,*,still=False):
    from .fire_hints import validate
    from .industry_incidents import _frame_audit
    from .industry_observation import _reading
    from .industry_video import consent_matches, CONTINUOUS_SECONDS
    validate(frame)
    data = frame.data
    if still and 'opening_source' in data:
        origin = data['opening_source']
        if ('pair_source' in data or origin['batch'] != 1
                or origin['clock'] != {'pts_us':None, 'ordinal':1}):
            return None
    else:
        origin = data['pair_source']
    features = data['features']
    if (frame.label is not None or frame.task_id or data.get('learned') or data.get('region')
            or not watch.enabled or not watch.data.get('activation') or not watch.data.get('continuous')
            or origin['watch'] != marker(watch,grant) or features['models'] != watch.data['models']
            or features['threshold'] != grant.data['threshold'] or features['secondary_score'] is None
            or not features['smoke_probability'] < features['threshold']
            or fire_sampling.hide_suggestions(watch,frame.observed)):
        return None
    actor = SimpleNamespace(workspace_id=p.workspace_id, user_id=watch.actor_id)
    source = _frame_audit(db,actor,frame.signal,'industry.video.frame')
    photo = _frame_audit(db,actor,frame.signal,_ACTION)
    if (source['watch'] != watch.id or source['endpoint'] != watch.data['endpoint']
            or source['models'] != features['models'] or source['secondary'] != features['secondary_score']
            or source['category'] not in ('weak','persistent')
            or source['receipt'] != origin['receipt'] or source['segment_batch'] != origin['batch']
            or source['media_clock'] != origin['clock']
            or any(k in source for k in ('view_changed','signal_missing','alarm_watch','adjacent'))
            or photo['app'] != grant.app_id or photo['release'] != grant.release_id
            or photo['image'] != data['photo'] or photo['sha'] != data['sha']):
        return None
    ticket = checked(scoped(db,VideoReadReservation,origin['receipt'],p))
    proof = ticket.data['receipt']['authority']
    request = ticket.data['receipt']['request']
    seconds = request['seconds']
    if (ticket.actor_id != watch.actor_id or ticket.channel_id != watch.channel_id
            or ticket.source_key != source['endpoint'] or not ticket.request_key.startswith('watch:')
            or request['mode'] != 'automatic' or not consent_matches(watch,grant,proof)
            or seconds > min(CONTINUOUS_SECONDS,watch.data['continuous_seconds'])
            or not 1 <= origin['batch'] <= 1+seconds*4//5
            or not ticket.created_at <= frame.observed < ticket.created_at+timedelta(seconds=seconds)):
        return None
    obs = scoped(db,Observation,frame.signal,p)
    if (obs.observed_at != frame.observed or not grant.enabled_at <= frame.observed <= obs.created_at
            or obs.data['extractor_id'] != grant.extractor_id or photo['input_hash'] != obs.data['input_hash']
            or obs.data['attributes']['smoke_probability'] != features['smoke_probability']):
        return None
    reading = _reading(db,p,grant,obs,checking=True)
    if not reading or not reading['metric_ok'] or reading['startup_mode'] != 'automatic':
        return None
    _, original = _photo(db,p,data['photo'],data['sha'])
    return SmokeFrame(frame.workspace_id,watch.channel_id,watch.data['proof'],data['sha'],frame.observed,
                      features['smoke_probability'],features['box'],features['secondary_score'],features['secondary_box']), original


def _location(observation,kind,threshold):
    if kind=='secondary':
        return auxiliary(observation.second_score,observation.second_box,threshold)
    if kind=='paired' and observation.score >= .2:
        return compact(observation.box)


def _matches(old,new,prior,current,match,threshold):
    """Check the same rules as fire_temporal._match using the two original detections."""
    a,b = old.data['pair_source'],new.data['pair_source']
    interval = match['media_interval_us']
    elapsed = round((new.observed-old.observed).total_seconds()*1_000_000)
    if (a['receipt']!=b['receipt'] or a['batch']>=b['batch']
            or not 0 < a['clock']['ordinal'] < b['clock']['ordinal']
            or b['clock']['pts_us']-a['clock']['pts_us'] != interval
            or abs(interval-elapsed)>500_000 or old.data['sha']==new.data['sha']):
        return None
    verdict = _judge(current,(prior,),threshold)
    if (verdict['alarm'] or verdict['support_count']<2 or verdict['category'] not in ('weak','persistent')
            or match['kind'] != ('paired' if verdict['follow_up'] else 'secondary')):
        return None
    box = _location(prior,match['kind'],threshold)
    if box:
        return dict(id=old.id,at=old.observed,box=box,current=match['box'])


def decorate(db,p,watch,grant,frame,item):
    """An unavailable earlier capture must not hide a verified current image."""
    from .fire_hints import _frames
    from .fire_review import FireFrame
    if p is None or 'pair_source' not in frame.data:
        return
    try:
        match = frame.data['temporal']
        interval = match['media_interval_us']
        if (type(interval) is not int or not 2_000_000 <= interval <= 6_000_000
                or not fire_sampling.is_admin(db,p.workspace_id,watch.actor_id)):
            return
        current = _verified(db,p,watch,grant,frame)
        threshold = grant.data['threshold']
        if current is None:
            return
        box = _location(current,match['kind'],threshold)
        if not box or box != match['box']:
            return
        item['review_cue'] = box
        earlier = datetime.fromisoformat(match['earlier'])
        if earlier.utcoffset() is None:
            return
        candidates = db.scalars(_frames(watch,grant).where(FireFrame.observed==earlier).limit(2)).all()
        if len(candidates)!=1 or candidates[0].data['sha']!=match['prior_sha']:
            return
        old = candidates[0]
        prior = _verified(db,p,watch,grant,old)
        if prior and (pair:=_matches(old,frame,prior,current,match,threshold)):
            item['comparison'] = pair
    except (HTTPException,KeyError,ValueError,TypeError,OverflowError,AttributeError):
        # Missing, expired or inconsistent evidence never authorizes a substitute.
        return
