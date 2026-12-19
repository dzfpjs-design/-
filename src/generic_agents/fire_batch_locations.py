"""Separate primary alarms on different photos from one fixed camera read."""
from datetime import datetime
from hashlib import sha256
from itertools import combinations

from .contracts import digest
from .fire_alarm_areas import distinct
from .smoke_sequence import _aligned, _box


def primary(result):
    if result['alarm'] and result['category'] in ('alert', 'broad') and not result.get('signal_missing'):
        return _box(result.get('follow_up_box'))


def present(box, positions):
    return bool(box and any(_aligned(box, entry['box'], .5) for entry in positions))


def visible(data, last, results, end, window, marker):
    """Keep the original, non-sliding reminder deadline for each visible location."""
    if not last or not last.get('alarm') or last.get('view_changed') or last.get('signal_missing'):
        return []
    boxes = [box for result in results if (box := primary(result))]
    peers = data.get('alarm_peers')
    previous = [last]
    if (isinstance(peers, dict) and isinstance(peers.get('positions'), list)
            and len(peers['positions']) <= 5 and peers.get('key') == digest(
                [marker, last.get('signal'), peers['positions']])):
        previous = peers['positions']
    elif len(boxes) < 2:
        return []
    elif last.get('other_wide'):
        previous.append(last['other_wide'])
    known = []
    for entry in previous:
        try:
            age = (end - datetime.fromisoformat(entry['at'])).total_seconds()
            box = _box(entry['box'])
            if (0 < age < window and box and any(_aligned(box, b, .5) for b in boxes)
                    and all(not _aligned(box, seen['box'], 0) for seen in known)):
                known.append(dict(at=entry['at'], box=list(box)))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return known


def remember(data, positions, marker):
    """Only the head is displayed in camera status. All photos have separate receipts."""
    prior = data.pop('alarm_peers', None)
    head = data.get('sent') or {}
    # The camera preview can show A after only B and C remain in the
    # frame. Keep B and C independent of which photo was chosen for preview.
    # A single survivor keeps its own timestamp, including when it is the
    # original preview. Never transfer this exception to a new signal.
    continuing = isinstance(prior, dict) and prior.get('head') == head.get('signal')
    if head.get('alarm') and head.get('signal') and positions and (len(positions) > 1 or continuing):
        data['alarm_peers'] = dict(head=head['signal'], positions=positions,
                                   key=digest([marker, head['signal'], positions]))


def select(batch, results, index, known, old, threshold):
    """Best mutually separated set in a burst of at most five originals.

    One wide box can straddle two precise primary alarms. Evaluate all subsets
    before breaking ties by the normal camera priority. An auxiliary box can
    never create a second alarm, nor can two readings of the same JPEG.
    """
    if not primary(results[index]) or len(results) > 5:
        return index, []
    boxes, photos = {}, {}
    for i, result in enumerate(results):
        box = primary(result)
        if (not box or result['smoke_probability'] < threshold
                or result.get('observation_issue') in ('stale', 'frozen')
                or ('adjacent' in result and not result.get('view_stable'))):
            continue
        boxes[i] = box
        photos[i] = sha256(batch[i][1]).hexdigest()
    if index not in boxes:
        return index, []
    fresh = {i for i in boxes if photos[i] not in old and not present(boxes[i], known)}
    ranked = sorted(boxes, key=lambda i: (i in fresh, i == index,
                                         results[i]['smoke_probability'], i), reverse=True)
    for size in range(len(ranked), 1, -1):
        for group in combinations(ranked, size):
            if (len({photos[i] for i in group}) != size
                    or not all(distinct(boxes[a], boxes[b]) for a, b in combinations(group, 2))):
                continue
            new = [i for i in group if i in fresh]
            if new:
                return new[0], new[1:]
            # Keep the original notice if every visible position was already
            # delivered. Do not raise a third task for a covering envelope.
            if all(present(boxes[i], known) for i in group):
                return group[0], []
    return index, []
