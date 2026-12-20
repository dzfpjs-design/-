"""One extra review photo for a separate, clock-verified point in the same read."""
from datetime import timedelta
from hashlib import sha256

from .fire_temporal import MAX_SECONDS, MAX_VIEWS, _eligible
from .fire_watch_focus import auxiliary, compact
from .smoke_detector import _judge
from .smoke_regions import distinct
from .smoke_sequence import SmokeFrame

REMINDER = timedelta(seconds=120)


def window_for(memory, binding, sequence):
    """Start empty on a different authorization, receipt, or skipped batch."""
    window = memory.get('temporal')
    if not window or window.next_batch != (binding, sequence):
        window = memory['temporal'] = ReviewWindow()
    window.next_batch = binding, sequence + 1
    return window


class ReviewWindow:
    """Live only inside one authorized decoder run. Never retain raw images."""

    def __init__(self):
        self.frames = {}
        self.anchor = None
        self.next_batch = None

    def candidates(self, row, batch, results, threshold):
        # Timeline.after already verified the media and reception clocks. Keep
        # both ends of each pair so that a moving box or a reused JPEG cannot
        # count as a second place. Never compare to this batch's own frames.
        incoming = {}
        pairs = {}
        for i, ((at, jpeg), result) in enumerate(zip(batch, results, strict=True)):
            if result['category'] != 'weak' or result.get('learned'):
                continue
            current = SmokeFrame(row.workspace_id, row.channel_id, row.data['proof'],
                                 sha256(jpeg).hexdigest(), at, result['smoke_probability'],
                                 result.get('box'), result.get('secondary_score'), result.get('secondary_box'))
            if not _eligible(current, threshold):
                continue
            incoming[current.frame_id, at.isoformat()] = current
            match = result.get('temporal_review') or {}
            if (not isinstance(match, dict) or type(match.get('media_interval_us')) is not int
                    or not isinstance(match.get('prior_sha'), str) or not isinstance(match.get('earlier'), str)):
                continue
            prior = self.frames.get((match.get('prior_sha'), match.get('earlier')))
            if not prior or prior.frame_id == current.frame_id:
                continue
            elapsed = (at - prior.captured_at) // timedelta(microseconds=1)
            interval = match['media_interval_us']
            if (not 2_000_000 <= elapsed <= MAX_SECONDS * 1_000_000
                    or not 2_000_000 <= interval <= 6_000_000 or abs(elapsed - interval) > 500_000):
                continue
            verdict = _judge(current, (prior,), threshold)
            if verdict['alarm'] or verdict['support_count'] < 2:
                continue
            kind = 'paired' if verdict['follow_up'] else 'secondary'
            boxes = [compact(f.box) if kind == 'paired' else auxiliary(f.second_score, f.second_box, threshold)
                     for f in (prior, current)]
            if all(boxes) and match.get('kind') == kind and compact(match.get('box')) == boxes[1]:
                pairs[i] = (at, boxes, {prior.frame_id, current.frame_id})
        self.frames.update(incoming)
        end = batch[-1][0]
        self.frames = {key: frame for key, frame in list(self.frames.items())[-MAX_VIEWS:]
                       if end - frame.captured_at <= timedelta(seconds=MAX_SECONDS)}
        return pairs

    def additional(self, pairs, last_temporal):
        if not self.anchor:
            return set()
        first, locations, photos = self.anchor
        if first.isoformat() != last_temporal:
            return set()
        return {i for i, (at, boxes, originals) in pairs.items()
                if timedelta(0) < at - first < REMINDER
                and photos.isdisjoint(originals)
                and all(distinct(a, b) for a in locations for b in boxes)}


def uninterrupted(results):
    return all(not r.get('alarm') and r.get('visibility') == 'detail'
               and not r.get('signal_missing') and not r.get('view_changed')
               and not (r.get('comparison_failed') or r.get('adjacent') or r.get('view_stable') is False)
               and r.get('observation_issue') not in ('frozen', 'stale', 'low_detail', 'auxiliary_unavailable')
               for r in results)
