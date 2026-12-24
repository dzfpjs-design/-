"""Short-lived feature handoff for one authorized fixed-camera read.

No pixels, credentials or reusable process state cross batches. The detector
still decides every alarm from the original frame. A match can prioritize
one extra picture for a person's attention.
"""
from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import sha256
import json

from .fire_visibility import breaks_view

MAX_VIEWS = 16
MAX_SECONDS = 6
MAX_GAP = 2
MAX_BYTES = 520 * 1024


def signature(context, segment):
    return sha256(json.dumps([segment,context['scope_id'],context['source_id'],context['view_id'],
                               context['threshold']],separators=(',',':')).encode()).hexdigest()


def _pack(view):
    f = view.observation
    return [f.captured_at.isoformat(),f.frame_id,view.pixels_sha256.hex(),list(view.shape),
            f.score,f.box,f.second_score,f.second_box,
            b64encode(view.points.astype('<f4',copy=False).tobytes()).decode('ascii'),
            b64encode(view.descriptors.tobytes()).decode('ascii')]


def _unpack(row,context):
    from .smoke_fixed_view import CameraView
    from .smoke_sequence import SmokeFrame
    import numpy as np
    stamp,photo,pixels,shape,score,box,other,location,xy,desc=row
    f=SmokeFrame(context['scope_id'],context['source_id'],context['view_id'],photo,
                 datetime.fromisoformat(stamp),score,box,other,location)
    points=np.frombuffer(b64decode(xy,validate=True),dtype='<f4').reshape(-1,2)
    descriptors=np.frombuffer(b64decode(desc,validate=True),dtype=np.uint8).reshape(-1,32)
    if (not 1<=len(points)<=500 or len(points)!=len(descriptors) or not np.isfinite(points).all()
            or not (0<=points.min() and points.max()<640) or len(bytes.fromhex(pixels))!=32
            or len(shape)!=2 or not all(type(x) is int and 128<=x<=8192 for x in shape)):
        raise ValueError('Invalid background features')
    return CameraView(f,tuple(shape),bytes.fromhex(pixels),points,descriptors,())


def _eligible(frame, threshold):
    from .smoke_detector import _broad, _secondary_candidate
    return (frame.score<threshold and frame.second_score is not None and
            (_secondary_candidate(frame,threshold) or
             (frame.score>=.2 and frame.box and not _broad(frame.box))))


def _match(view, history, threshold):
    from .smoke_detector import _broad, _judge
    from .smoke_fixed_view import comparable_views
    frame=view.observation
    for prior in comparable_views(view,history):
        p=prior.observation
        if not _eligible(p,threshold):
            continue
        verdict=_judge(frame,(p,),threshold)
        # Auxiliary-only repeats purposely have no actionable follow_up_box.
        box=verdict['follow_up_box'] if verdict['follow_up'] else verdict['secondary_box']
        if (not verdict['alarm'] and verdict['support_count']>1 and box and not _broad(box)
                and verdict['category'] in ('weak','persistent')):
            if verdict['category']=='persistent' and (not p.box or _broad(p.box)):
                continue
            return dict(earlier=p.captured_at.isoformat(),prior_sha=p.frame_id,
                        box=box,kind='paired' if verdict['follow_up'] else 'secondary')
    return None


def handoff(detector,frames,context,rows,window,*,paired=False):
    """Return the next bounded envelope. Never install history in a pool worker."""
    if not context.get('view_id') or not window.get('segment'):
        return {}
    binding=signature(context,window['segment'])
    before=window.get('history',{})
    sequence=window['batch']
    key=tuple(context[name] for name in ('scope_id','source_id','view_id','threshold'))
    incoming={(v.observation.frame_id,v.observation.captured_at):v for v in detector._history.get(key,())}
    prior=[]
    last=None
    still=None
    if before.get('binding')==binding and before.get('batch')==sequence-1:
        raw=before['views']
        if len(raw)>MAX_VIEWS:
            raise ValueError('Too many prior views')
        prior=[_unpack(v,context) for v in raw]
        last=datetime.fromisoformat(before['at'])
        still=before.get('still')
        if (any(v.observation.captured_at>last for v in prior)
                or any(x.observation.captured_at>=y.observation.captured_at for x,y in zip(prior,prior[1:]))):
            raise ValueError('Prior clock mismatch')
    from .fire_backdrop import assess
    bound = before.get('binding') == binding and before.get('batch') == sequence-1
    area = dict(window['area']) if 'area' in window else None
    # The first exposure in an optional successor check may be the exact
    # already-scored tail of the prior batch. It cannot count as a new vote
    # or as a clock reset. Check the successor against the original landmarks,
    # while preserving the prohibition on location evidence from a pair alone.
    tail = (paired and bound and len(frames)==2 and last==frames[0][0]
            and 0 < (frames[1][0]-last).total_seconds() <= .5
            and before.get('stable_tail')==sha256(frames[0][1]).hexdigest()
            and area and area.get('origin') and not (area.get('pending') or area.get('reconnecting'))
            and rows[0].get('visibility')=='detail' and not rows[0].get('signal_missing')
            and rows[0].get('observation_issue') in (None,'single_frame','secondary_repeat'))
    offset = 1 if tail else 0
    reference, affected, waiting = assess(frames[offset:], rows[offset:], incoming,
                                          before if bound else {}, MAX_GAP, area=area)
    if tail:
        rows[0]['view_check'] = 'checking'
        if rows[1].pop('view_stable',None):
            rows[1]['view_check'] = 'checking'
    for row in affected:
        row['view_changed'] = True
    current=[]
    matches=[]
    for row,(at,jpeg) in zip(rows,frames,strict=True):
        if last is not None and not 0<(at-last).total_seconds()<=MAX_GAP:
            prior.clear()
            current.clear()
            still=None
        last=at
        view=incoming.get((sha256(jpeg).hexdigest(),at))
        if view is None:
            still=None
        elif still and still[0]==view.pixels_sha256.hex():
            still=[still[0],still[1],still[2]+1]
            if still[2]>=3 and (at-datetime.fromisoformat(still[1])).total_seconds()>=2:
                row.update(needs_observation=True,observation_issue='frozen',
                           observation_reason='监控画面持续未变化，请检查视频连接并调看其他机位。')
        else:
            still=[view.pixels_sha256.hex(),at.isoformat(),1]
        # Never carry a weak match through an unconfirmed change of scene,
        # even if a later frame in the same batch returns to the original view.
        if (not view or view.descriptors is None or breaks_view(row)
                or row.get('visibility')!='detail'
                or row.get('observation_issue') in ('low_detail','stale','frozen','auxiliary_unavailable')):
            prior.clear()
            current.clear()
            continue
        prior=[v for v in prior if (at-v.observation.captured_at).total_seconds()<=MAX_SECONDS]
        if any(v.pixels_sha256==view.pixels_sha256 for v in prior+current):
            prior.clear()
            current.clear()
            continue
        if _eligible(view.observation,context['threshold']):
            if prior and not row['alarm'] and not row['follow_up']:
                match=_match(view,prior,context['threshold'])
                if match:
                    matches.append((row,match))
            current.append(view)
    result=dict(binding=binding,batch=sequence,at=last.isoformat(),still=still,
                views=[_pack(v) for v in (prior+current)[-MAX_VIEWS:]])
    if reference:
        result['backdrop'] = reference
    if area is not None:
        result['area'] = area
        if (not paired and rows[-1].get('view_stable') is True and not breaks_view(rows[-1])
                and rows[-1].get('observation_issue') in (None,'single_frame','secondary_repeat')
                and rows[-1].get('visibility')=='detail' and not rows[-1].get('signal_missing')):
            result['stable_tail'] = sha256(frames[-1][1]).hexdigest()
    if waiting:
        result['checking_since'] = waiting.isoformat()
    if len(json.dumps(result))>MAX_BYTES:
        raise ValueError('Excessive feature packet')
    for row,match in matches:
        row['temporal_review']=match
    return result
