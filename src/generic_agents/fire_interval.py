"""An optional, bounded second look inside one authorized fixed-camera interval."""
from collections import namedtuple
from datetime import timedelta
from hashlib import sha256
import logging

from .fire_adjacent import ReviewBusy
from .fire_media_clock import UNKNOWN
from .fire_visibility import breaks_view
from .smoke_sequence import _aligned, _box

MAX_UNSAMPLED = 3
MAX_GAP_US = 250_000
_Sample = namedtuple('_Sample', 'stamp pts ordinal result raw')


def usable(value):
    return (not value.get('signal_missing') and not breaks_view(value)
            and not value.get('alarm') and _box(value.get('box')) is not None)


def _opening_score(score, threshold):
    return max(.4, threshold-.1) <= score < threshold


def request(first, second, threshold, opening):
    """Return the side of the interval to recheck. Weak scores never trigger an alarm."""
    if not usable(first) or not usable(second):
        return None
    a,b = first['smoke_probability'], second['smoke_probability']
    if max(a,b) >= threshold:
        return None
    if opening and _opening_score(a,threshold):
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
    """Per read, one opening/tail scan and at most one later stable-view pair."""
    def __init__(self):
        self.previous = None
        self.spent = False
        self.followed = False

    def release(self, plan):
        """An unstarted review must not consume a slot for this read."""
        _,side,_,anchor = plan
        if side == 'start' and anchor.ordinal != 1:
            self.followed = False
        else:
            self.spent = False

    def plan(self, batch, results, threshold):
        previous, self.previous = self.previous, None
        if self.spent and self.followed:
            return None
        # Keep at most one JPEG across batches. Clearing the clock also
        # releases the previous image. Never take a candidate across a read.
        last_pts, last_n = batch.media[-1]
        if last_pts != UNKNOWN and usable(results[-1]):
            keep = (last_n == 1 or not self.followed and results[-1].get('view_stable') is True)
            keep = keep and _opening_score(results[-1]['smoke_probability'],threshold)
            self.previous = _Sample(batch[-1][0], last_pts, last_n, results[-1],
                                    batch[-1][1] if keep else None)
        if any(r['alarm'] for r in results):
            return None
        later = None
        for i,((stamp,image),(pts,n),result) in enumerate(zip(batch,batch.media,results,strict=True)):
            prior = previous
            previous = _Sample(stamp,pts,n,result,image)
            available = batch.interval.get(n)
            if not prior or not available:
                continue
            start, then, index, old, _ = prior
            if (min(then,pts)==UNKNOWN or not 0<pts-then<=2_000_000 or
                    not timedelta(0)<stamp-start<=timedelta(seconds=2) or n<=index+1):
                continue
            # Only the immediate successor can recover a missed opening. The
            # alternate direction checks the last three consecutive skipped frames.
            head,tail=[],[]
            for frame in available:
                at,_,clock,num=frame
                if not (start < at < stamp and then < clock < pts and index < num < n):
                    continue
                if (prior.raw is not None and num==index+1 and clock-then<=MAX_GAP_US
                        and frame[1] != prior.raw and frame[1] != image
                        and at-start<=timedelta(milliseconds=500)):
                    head.append(frame)
                if (n-num<=MAX_UNSAMPLED and pts-clock<=MAX_GAP_US
                        and stamp-at<=timedelta(milliseconds=500)):
                    tail.append(frame)
            if (not self.followed and index>1 and head and old.get('view_stable') is True
                    and result.get('view_stable') is True and request(old,result,threshold,True)=='start'
                    and (later is None or old['smoke_probability'] > later[3].result['smoke_probability'])):
                later = i,'start',head[:1],prior
            side = None if self.spent else request(old,result,threshold,index==1 and bool(head))
            if not side:
                continue
            choices,anchor = (head,prior) if side=='start' else (tail,previous)
            if choices:
                self.spent=True
                if self.previous and self.previous.raw is None:
                    self.previous=None
                return i,side,choices[:MAX_UNSAMPLED],anchor
        if later:
            self.followed=True
            if self.spent:
                self.previous=None
            elif self.previous:
                self.previous=self.previous._replace(raw=None)
            return later
        return None


def recover(plan, batch, results, context, pins, validate, infer):
    """Rescore the real JPEG and its original anchor in the isolated inference worker."""
    i,side,choices,anchor = plan
    threshold = context['threshold']
    check = dict(context,_check_pairs=True)
    # Each pair needs its own background and timestamps. Do not reuse a
    # descriptor or a visibility decision from an unrelated frame.
    found=[]
    checked = 0
    interrupted = 'busy'
    for frame in choices:
        pair = [frame[:2],(anchor.stamp,anchor.raw)]
        if side=='start':
            pair.reverse()
        validate()
        try:
            rows = infer(pair,check,pins,validate)
        except ReviewBusy:
            # Preserve already verified pairs, but yield the remaining slots.
            break
        except (TimeoutError, ConnectionError, EOFError) as exc:
            # A later optional worker can fail after a primary alarm was
            # independently verified. Never bypass revocation or model checks.
            if not found:
                raise
            validate()
            logging.getLogger(__name__).warning('camera interval interrupted (%s)', type(exc).__name__)
            interrupted = 'failed'
            break
        validate()
        checked += 1
        if len(rows)!=2 or rows[0].get('pair_aligned') is not True:
            continue
        candidate,again = rows[::-1] if side=='start' else rows
        if (usable(again) and confirms(candidate,anchor.result,threshold)
                and confirms(candidate,again,threshold)
                and not candidate.get('signal_missing') and not breaks_view(candidate)):
            found.append((frame,candidate))
    if found:
        (at,raw,pts,n), best = max(found,key=lambda r:r[1]['smoke_probability'])
        best.pop('temporal_review',None)
        best['media_clock']=dict(pts_us=pts,ordinal=n)
        best['adjacent']=dict(side=side,trigger_ordinal=anchor.ordinal,trigger_pts_us=anchor.pts,
            trigger_sha=sha256(anchor.raw).hexdigest(),
            trigger_probability=anchor.result['smoke_probability'])
        batch.insert_recovered(i, (at,raw,pts,n), results, best)
    stats = dict(interval_checked=checked, interval_confirmed=len(found)) if checked else {}
    if checked < len(choices):
        stats[interrupted] = 1
    return stats
