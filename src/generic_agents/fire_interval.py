"""An optional, bounded second look inside one authorized fixed-camera interval."""
from datetime import timedelta
from hashlib import sha256

from .fire_media_clock import UNKNOWN
from .smoke_sequence import _aligned, _box

MAX_UNSAMPLED = 3
MAX_GAP_US = 250_000


def usable(value):
    return (not any(value.get(field) for field in ('signal_missing','view_changed','comparison_failed'))
            and not value.get('alarm') and _box(value.get('box')) is not None)


def request(first, second, threshold, opening):
    """Return the side of the interval to recheck. Weak scores never trigger an alarm."""
    if not usable(first) or not usable(second):
        return None
    a,b = first['smoke_probability'], second['smoke_probability']
    if max(a,b) >= threshold:
        return None
    if opening and a >= max(.4,threshold-.1):
        return 'start'
    if (a>=max(.20,threshold-.30) and b>=max(.30,threshold-.20)
            and max(a,b)>=max(.35,threshold-.15) and _aligned(first['box'],second['box'],.50)):
        return 'end'
    return None


def confirms(candidate, anchor, threshold):
    return (candidate['alarm'] and candidate['smoke_probability'] >= threshold
            and _box(candidate.get('box')) and usable(anchor)
            and _aligned(candidate['box'],anchor['box'],.30))


class Review:
    """One opening or repeated-plume check per read, always subordinate to a primary alarm."""
    def __init__(self):
        self.previous = None
        self.spent = False

    def plan(self, batch, results, threshold):
        previous = self.previous
        self.previous = (batch[-1][0],*batch.media[-1],results[-1])
        if self.spent or any(r['alarm'] for r in results):
            return None
        for i,((stamp,_),(pts,n),result) in enumerate(zip(batch,batch.media,results,strict=True)):
            prior = previous
            previous = (stamp,pts,n,result)
            available = batch.interval.get(n)
            if not prior or not available:
                continue
            start, then, index, old = prior
            if (min(then,pts)==UNKNOWN or not 0<pts-then<=2_000_000 or
                    not timedelta(0)<stamp-start<=timedelta(seconds=2) or n<=index+1):
                continue
            side = request(old,result,threshold,i>0 and index==1)
            if not side:
                continue
            # Only the immediate successor can recover a missed opening. The
            # alternate direction checks the last three consecutive skipped frames.
            choices=[]
            for at,raw,clock,num in available:
                if not (start < at < stamp and then < clock < pts and index < num < n):
                    continue
                if side=='start':
                    eligible = (num==index+1 and clock-then<=MAX_GAP_US
                                and at-start<=timedelta(milliseconds=500))
                else:
                    eligible = (n-num<=MAX_UNSAMPLED and pts-clock<=MAX_GAP_US
                                and stamp-at<=timedelta(milliseconds=500))
                if eligible:
                    choices.append((at,raw,clock,num))
            if choices:
                self.spent=True
                return i,side,choices[:MAX_UNSAMPLED]
        return None


def recover(plan, batch, results, context, pins, validate, infer):
    """Rescore the real JPEG and its original anchor in the isolated inference worker."""
    i,side,choices = plan
    anchor = i-1 if side=='start' else i
    threshold = context['threshold']
    check = dict(context,_check_pairs=True)
    # Each pair needs its own background and timestamps. Do not reuse a
    # descriptor or a visibility decision from an unrelated frame.
    found=[]
    for frame in choices:
        pair = [frame[:2],batch[anchor]]
        if side=='start':
            pair.reverse()
        validate()
        rows = infer(pair,check,pins,validate)
        validate()
        if len(rows)!=2 or rows[0].get('pair_aligned') is not True:
            continue
        candidate,again = rows[::-1] if side=='start' else rows
        if (usable(again) and confirms(candidate,results[anchor],threshold)
                and confirms(candidate,again,threshold)
                and not any(candidate.get(k) for k in ('signal_missing','view_changed','comparison_failed'))):
            found.append((frame,candidate))
    if found:
        (at,raw,pts,n), best = max(found,key=lambda r:r[1]['smoke_probability'])
        other,number = batch.media[anchor]
        best.pop('temporal_review',None)
        best['media_clock']=dict(pts_us=pts,ordinal=n)
        best['adjacent']=dict(side=side,trigger_ordinal=number,trigger_pts_us=other,
            trigger_sha=sha256(batch[anchor][1]).hexdigest(),
            trigger_probability=results[anchor]['smoke_probability'])
        batch.insert(i,(at,raw))
        batch.media.insert(i,(pts,n))
        results.insert(i,best)
    return dict(interval_checked=len(choices),interval_confirmed=len(found))
