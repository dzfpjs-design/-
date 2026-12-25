"""Associate separate smoke reports from one sparse camera read. Never infer continuous coverage."""
from datetime import timedelta
from io import BytesIO

from PIL import Image,ImageChops,ImageStat

from .contracts import digest
from .fire_visibility import breaks_view
from .smoke_sequence import _aligned,_box,_unit


def consistent(box,other,threshold):
    a,b = _box(box),_box(other)
    return bool(a and b and _aligned(a,b,threshold))


def sample(signal,receipt,batch,result,sha):
    """Only automatic, localized, unambiguous one-frame emissions can be candidates."""
    box = _box(result.get('box'))
    secondary = result.get('secondary_score')
    if (not box or result.get('category')!='alert' or not result.get('alarm')
            or not result.get('media_clock') or result.get('visibility')!='detail'
            or breaks_view(result) or result.get('signal_missing') or result.get('learned')
            or result.get('other_primary') or result.get('observation_issue') in ('stale','frozen','low_detail')
            or result.get('follow_up_box')!=result['box']
            or max(box[2]-box[0],box[3]-box[1])>.15
            or not _unit(secondary) or secondary<.3 or not consistent(box,result.get('secondary_box'),.25)):
        return {}
    return dict(single_sample=stamp(signal,receipt,batch,result['media_clock'],box,secondary,sha))


def stamp(signal,receipt,batch,clock,box,secondary,sha):
    return digest(['single-camera-sample-v1',signal,receipt,batch,clock,list(box),secondary,sha])


def adjacent(before,after,elapsed):
    """Positive elapsed time alone cannot establish adjacency."""
    a,b = before['media_clock'],after['media_clock']
    fields = (before['segment_batch'],after['segment_batch'],a['ordinal'],b['ordinal'],a['pts_us'],b['pts_us'])
    if not all(type(v) is int and v>=0 for v in fields):
        return False
    media = b['pts_us']-a['pts_us']
    return (before['segment_batch']+1==after['segment_batch'] and a['ordinal']+1==b['ordinal']
            and 2000000<media<=10000000 and timedelta(seconds=2)<elapsed<=timedelta(seconds=10)
            and abs(media-round(elapsed.total_seconds()*1000000))<=500000
            and consistent(before['box'],after['box'],.5))


def background(raw, *, bounds=(1280,720)):
    with Image.open(BytesIO(raw)) as img:
        if img.format!='JPEG' or not (96<=img.width<=bounds[0] and 54<=img.height<=bounds[1]):
            return None
        small = img.convert('L').resize((96,54))
        if ImageStat.Stat(small).stddev[0]<12:
            return None
        return img.size,small


def same_scene(a,b):
    return bool(a and b and a[0]==b[0] and ImageStat.Stat(ImageChops.difference(a[1],b[1])).rms[0]<=6)


def pending(db,p,app,row,sign,previous):
    from .fire_alarm_areas import checked
    from .fire_notice import authenticated
    from .industry_camera_reports import _ACTION,_photo
    from .industry_incidents import _camera_history,_frame_audit,_incident
    from .industry_observation import _grants,_reading,CHECK_ERRORS
    from .industry_video import _row
    from .models import Observation
    from .services import scoped
    if (not previous or row.status!='pending' or row.accepted_by or row.history
            or row.release_id!=app['release_id'] or row.created_by!=p.user_id
            or sign.get('delayed') or sign.get('supplement_request')):
        return False
    try:
        signal = sign['signal_id']
        tip = _frame_audit(db,p,signal,'industry.video.frame')
        if not tip.get('single_sample'):
            return False
        incident = _incident(db,row)
        if incident and incident.reports:
            return False
        grant = db.scalar(_grants(p,app).filter_by(id=sign['grant_id'],bound=True))
        if not grant or grant.version!=sign['grant_version']:
            return False
        watch = _row(db,p,grant)
        if not watch or not watch.enabled or not watch.data.get('continuous'):
            return False
        # Bound both duration and drift to the original camera report. Reading
        # windows are at most 60s and samples here must be over 2s apart.
        history = list(db.scalars(_camera_history(db,p,row,sign).limit(31)))
        if not history or len(history)>29 or history[0]!=previous or signal in history:
            return False
        first = history[-1]
        entries = {}
        for key in dict.fromkeys((signal,previous,first)):
            frame = tip if key==signal else _frame_audit(db,p,key,'industry.video.frame')
            if (frame.get('category')!='alert' or frame.get('receipt')!=tip['receipt']
                    or not frame.get('single_sample') or frame.get('supplement_task') or frame.get('other_primary')):
                return False
            obs = scoped(db,Observation,key,p)
            reading = _reading(db,p,grant,obs)
            if not reading or not authenticated(db,p,app,grant,obs,reading):
                return False
            photo = _frame_audit(db,p,key,_ACTION)
            regions = checked(watch,grant,key,photo,frame)
            if len(regions)!=1 or frame['single_sample']!=stamp(key,frame['receipt'],frame['segment_batch'],
                    frame['media_clock'],frame['box'],frame['secondary'],photo['sha']):
                return False
            entries[key] = (obs.observed_at,frame,photo)
        began,anchor,_ = entries[first]
        at,last,_ = entries[previous]
        end,_,_ = entries[signal]
        if not (began<=at<end<began+timedelta(seconds=60)
                and adjacent(last,tip,end-at) and consistent(anchor['box'],tip['box'],.4)):
            return False
        scenes = {k:background(_photo(db,p,r['image'],r['sha'])[1]) for k,(_,_,r) in entries.items()}
        return same_scene(scenes[signal],scenes[previous]) and same_scene(scenes[signal],scenes[first])
    except CHECK_ERRORS+(AttributeError,OverflowError,Image.DecompressionBombError):
        return False
