"""Separate primary alarms on different photos from one fixed camera read."""
from datetime import datetime
from hashlib import sha256
from itertools import combinations

from .contracts import digest
from .fire_adjacent import dual_recovery
from .fire_alarm_areas import distinct, same_photo
from .fire_visibility import breaks_view
from .smoke_sequence import _aligned, _box, _unit


def primary(result):
    if result['alarm'] and result['category'] in ('alert', 'broad') and not result.get('signal_missing'):
        return _box(result.get('follow_up_box'))


def present(box, positions):
    return bool(box and any(_aligned(box, entry['box'], .5) for entry in positions))


def details(row, grant, batch, results):
    positions = {}
    for i, result in enumerate(results):
        hints = same_photo(row, grant, result, batch[i][0])
        if hints:
            positions[i] = [hint['box'] for hint in hints]
    return positions


def additions(positions, known):
    return {i:count for i, boxes in positions.items()
            if (count := sum(all(distinct(box, p['box']) for p in known) for box in boxes))}


def _tracked(data, last, marker):
    peers = data.get('alarm_peers')
    if (isinstance(peers, dict) and isinstance(peers.get('positions'), list)
            and len(peers['positions']) <= 20 and peers.get('key') == digest(
                [marker, last.get('signal'), peers['positions']])):
        return peers['positions']


def _usable(result):
    return (not breaks_view(result) and result.get('observation_issue') not in ('stale', 'frozen')
            and ('adjacent' not in result or result.get('view_stable')))


def supported_dip(batch, results, previous, last, threshold):
    """A single brief score dip may preserve, but never start, a small smoke track."""
    if (not previous or not last or not last.get('alarm') or not previous.get('last')
            or previous['last'] != last.get('signal') or last.get('view_unverified')
            or last.get('view_changed') or last.get('signal_missing') or len(results) < 3):
        return None
    weak = [i for i, r in enumerate(results) if not r['alarm']]
    if len(weak) != 1 or not 0 < weak[0] < len(results)-1:
        return None
    i = weak[0]
    middle = results[i]
    if (middle.get('category') != 'persistent' or not middle.get('follow_up')
            or middle.get('support_count') != 2 or not _unit(middle.get('smoke_probability'))
            or not max(.4, threshold-.05) <= middle['smoke_probability'] < threshold):
        return None
    media = getattr(batch, 'media', None)
    if not media or len(media) != len(batch) or len({raw for _, raw in batch}) != len(batch):
        return None
    before, after = i-1, i+1
    elapsed = (batch[after][0]-batch[before][0]).total_seconds()
    span = media[after][0]-media[before][0]
    if (not 0 < elapsed <= 1 or not 0 < span <= 1_000_000
            or abs(span-1_000_000*elapsed) > 250_000):
        return None
    origin = _box(previous.get('origin'))
    if not origin:
        return None
    for result in results:
        box = _box(result.get('box'))
        second = _box(result.get('secondary_box'))
        if (result.get('view_stable') is not True or result.get('view_check')
                or not _usable(result) or result.get('visibility') != 'detail'
                or result.get('signal_missing') or result.get('needs_observation')
                or result.get('observation_issue') or result.get('other_primary')
                or result.get('adjacent') or not box or not second
                or not _unit(result.get('secondary_score'))
                or result['secondary_score'] < max(.5, threshold)
                or box != _box(result.get('follow_up_box'))
                or not _aligned(origin, box, .65) or not _aligned(box, second, .5)):
            return None
    return middle


def boundary_repeat(data, last, results, stamp, window):
    """An area-cutoff wobble can share a reminder, never a plume proof."""
    from .smoke_detector import _broad
    latest = data.get('latest') or {}
    if (not last or not last.get('alarm') or not last.get('signal')
            or last.get('view_changed') or last.get('view_unverified') or last.get('signal_missing') or data.get('issue')
            or not latest.get('alarm') or latest.get('camera_fault') or latest.get('degraded')
            or not (head := _box(last.get('box')))):
        return False
    try:
        age = (stamp - datetime.fromisoformat(last['at'])).total_seconds()
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if not 0 < age < window:
        return False
    crossing = data.get('boundary_signal') == last['signal']
    for result in results:
        # Compare every photo to the original, never to a drifting neighbour.
        box = primary(result)
        if (not box or not _usable(result) or result.get('secondary_score') is None
                or result.get('view_stable') is False or not _aligned(box, head, .95)):
            return False
        crossing |= _broad(box) != _broad(head)
    return crossing


def returning_preview(data, last, result, marker, stamp, window):
    """A retained preview can outlive its position in the preceding read."""
    box = primary(result)
    head = _box((last or {}).get('box'))
    if not (box and head and _usable(result) and _aligned(box, head, 0)
            and last.get('alarm') and last.get('signal') and not last.get('signal_missing')
            and not last.get('view_changed') and not last.get('view_unverified')):
        return False
    prior = _tracked(data, last, marker)
    if not prior or data['alarm_peers'].get('head') != last['signal']:
        return False
    # A small plume can return inside an old broad preview. When the box
    # has changed, require both locations to be separate from every survivor.
    # A resized box alone does not establish that the old plume disappeared.
    resized = not _aligned(box, head, .5)
    if resized and (result.get('visibility', 'detail') != 'detail'
                    or result.get('observation_issue') == 'low_detail'):
        return False
    for entry in prior:
        try:
            age = (stamp - datetime.fromisoformat(entry['at'])).total_seconds()
            survivor = _box(entry['box'])
        except (KeyError, TypeError, ValueError, OverflowError):
            return False
        if not (0 < age < window and distinct(box, survivor)):
            return False
        if resized and (not distinct(head, survivor) or entry.get('photo') == last['signal']):
            return False
    return True


def visible(data, last, results, end, window, marker, positions=None, *, prefix=False):
    """Keep the original, non-sliding reminder deadline for each visible location."""
    if (not last or not last.get('alarm') or last.get('view_changed')
            or last.get('view_unverified') or last.get('signal_missing')):
        return []
    boxes = [box for result in results if (box := primary(result))]
    boxes.extend(box for group in (positions or {}).values() for box in group)
    previous = _tracked(data, last, marker)
    if previous is None:
        if len(boxes) < 2 and not prefix:
            return []
        previous = [last]
        if last.get('other_wide'):
            previous.append(last['other_wide'])
    known, unseen = [], []
    for entry in previous:
        try:
            age = (end - datetime.fromisoformat(entry['at'])).total_seconds()
            box = _box(entry['box'])
            if not (0 < age < window and box):
                continue
            point = dict(at=entry['at'], box=list(box))
            if isinstance(entry.get('photo'), str):
                point['photo'] = entry['photo']
            if any(_aligned(box, b, .5) for b in boxes):
                if all(not _aligned(box, seen['box'], 0) for seen in known):
                    known.append(point)
            elif 'photo' in point:
                unseen.append(point)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    # A weak secondary plume can drop out while its neighbour is still
    # visible. Only the same delivered original can bridge that dropout,
    # and never beyond the original reminder deadline.
    visible_photos = {p['photo'] for p in known if 'photo' in p}
    known.extend(p for p in unseen if p['photo'] in visible_photos)
    return known[:20]


def delivered(known, index, positions, result, stamp, signal):
    lead = primary(result)
    if not lead:
        return
    if index in positions:
        boxes = [lead, *positions[index]]
        known[:] = [p for p in known if not any(_aligned(p['box'], box, .5) for box in boxes)]
        known[:0] = [dict(at=stamp.isoformat(), box=list(b), photo=signal) for b in boxes]
    elif not present(lead, known):
        known.insert(0, dict(at=stamp.isoformat(), box=list(lead)))
    del known[20:]


def remember(data, positions, marker, *, after_break=False):
    """Only the head is displayed in camera status. All photos have separate receipts."""
    prior = data.pop('alarm_peers', None)
    head = data.get('sent') or {}
    # The camera preview can show A after only B and C remain in the
    # frame. Keep B and C independent of which photo was chosen for preview.
    # A single survivor keeps its own timestamp, including when it is the
    # original preview. Never transfer this exception to a new signal.
    continuing = isinstance(prior, dict) and prior.get('head') == head.get('signal')
    # One delivered location after a broken read has no single-plume
    # predecessor. Still retain that location's own reminder deadline.
    if head.get('alarm') and head.get('signal') and positions and (len(positions) > 1 or continuing or after_break):
        data['alarm_peers'] = dict(head=head['signal'], positions=positions,
                                   key=digest([marker, head['signal'], positions]))


def stretches(results, cuts):
    """Pixel locations are comparable only between two breaks in the camera view."""
    run = 0
    groups = []
    previous = None
    for i, result in enumerate(results):
        state = 'missing' if result.get('signal_missing') else 'pan' if breaks_view(result) else None
        if i in cuts or state != previous:
            run += 1
        groups.append(run)
        previous = state
    return groups


def separate_views(batch, results, index, others, groups, old, known):
    """Keep an alarm even when a different stretch has no trustworthy box."""
    picks = [index, *others]
    origins = {}
    for i, (_, raw) in enumerate(batch):
        if results[i]['alarm'] and not results[i].get('signal_missing'):
            origins.setdefault(raw, i)
    fresh = set()
    visible = set()
    keep = []
    for i in picks:
        original = origins.get(batch[i][1], i)
        if groups[original] != groups[i]:
            i = original
        sha = sha256(batch[i][1]).hexdigest()
        if sha not in old and sha not in fresh:
            fresh.add(sha)
            visible.add(groups[i])
            keep.append(i)
    for i in sorted(range(len(results)),key=lambda j:results[j]['smoke_probability'],reverse=True):
        r = results[i]
        if (not r['alarm'] or groups[i] in visible or r.get('signal_missing')
                or groups[origins[batch[i][1]]] != groups[i]
                or r.get('observation_issue') in ('frozen','stale')
                or (not groups[i] and present(primary(r),known))):
            continue
        sha = sha256(batch[i][1]).hexdigest()
        if sha not in old and sha not in fresh:
            fresh.add(sha)
            visible.add(groups[i])
            keep.append(i)
    return (keep[0],keep[1:]) if keep else (index,[])


def select(batch, results, index, known, old, threshold, positions=None, *, groups=None):
    """Select from at most five normal samples, plus two bound lookbacks.

    One wide box can straddle two precise primary alarms. Evaluate all subsets
    before breaking ties by the normal camera priority. An auxiliary box can
    never create a second alarm, nor can two readings of the same JPEG.
    """
    if not primary(results[index]) or (len(results) > 5 and not dual_recovery(batch, results)):
        return index, []
    groups = groups or [0] * len(results)
    boxes, photos, first = {}, {}, {}
    for i, result in enumerate(results):
        box = primary(result)
        moving = breaks_view(result) and groups[i]
        # A distinct change of view can itself contain a primary alarm. Keep
        # only a usable original, except for the original single-alert path.
        eligible = _usable(result) or (moving and (i == index or
                    result.get('observation_issue') not in ('stale', 'frozen')))
        if not box or result['smoke_probability'] < threshold or not eligible:
            continue
        photo = sha256(batch[i][1]).hexdigest()
        # A replay cannot occupy a later scene while a weaker photo of the
        # very same plume occupies its original scene. Also bind the preview
        # to the first receipt, so replay cannot extend the reminder clock.
        origin = first.setdefault(photo, i)
        if groups[origin] != groups[i]:
            if i == index:
                index = origin
            continue
        boxes[i] = box
        photos[i] = photo
    preferred = index
    if index not in boxes:
        # A frozen repeat can win the normal latest-frame tie break. Represent
        # it only by the same primary result on a usable copy in this batch.
        # A lone alarm still follows the original selection and fault path.
        winner = results[index]
        if winner.get('observation_issue') != 'frozen':
            return index, []
        preferred = next((i for i in reversed(boxes)
                          if batch[i][1] == batch[index][1]
                          and boxes[i] == primary(winner)
                          and results[i]['smoke_probability'] == winner['smoke_probability']), None)
        if preferred is None:
            return index, []
    # Prior receipts cover only the uninterrupted prefix of this read.
    fresh = {i for i in boxes if photos[i] not in old and (groups[i] or not present(boxes[i], known))}
    new_details = additions(positions or {}, known)
    ranked = sorted(boxes, key=lambda i: (i in fresh, groups[i], new_details.get(i,0), i == preferred,
                                         results[i]['smoke_probability'], i), reverse=True)
    for size in range(len(ranked), 1, -1):
        for group in combinations(ranked, size):
            if (len({photos[i] for i in group}) != size
                    or not all(groups[a] != groups[b] or (not breaks_view(results[a])
                               and distinct(boxes[a], boxes[b])) for a, b in combinations(group, 2))):
                continue
            new = [i for i in group if i in fresh]
            if new:
                # Do not repeat a location already marked on a better original.
                chosen, covered = [], []
                for i in new:
                    if chosen and groups[i] != groups[chosen[-1]]:
                        covered.clear()
                    details = (positions or {}).get(i, [])
                    if present(boxes[i], covered) and all(present(b, covered) for b in details):
                        continue
                    chosen.append(i)
                    covered.extend(dict(box=b) for b in [boxes[i], *details])
                return chosen[0], chosen[1:]
            # Keep the original notice if every visible position was already
            # delivered. Do not raise a third task for a covering envelope.
            if all(not groups[i] and present(boxes[i], known) for i in group):
                return group[0], []
    return index, []
