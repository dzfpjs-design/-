"""Offline 462-frame development replay. No model execution, network or business writes.

Manual boxes measure association with perfect localization. The two other runs use the
gateway JPEG's top primary and (optionally) its recorded additional primary boxes.
Neither an auxiliary model nor a crop is another primary detection. Each labelled
transition concerns visible plumes, never a verified fire identity or a dispatch.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from generic_agents import fire_area_match as runtime
from generic_agents.fire_watch_focus import compact
from generic_agents.smoke_regions import confirmed
from generic_agents.smoke_sequence import _box, _unit
from scripts import fire_position_budget as budget, fire_track_score as track
from scripts.fire_onset import fingerprint, read, require


# Only the archive branch of fire_position_comparison. No other evaluation sets.
ARCHIVE = 'd51054a375bf933e7ce0afece27e8950e28e98242d6b2461aa7f14a07d7f80d5'
METHODS = ('manual', 'top1', 'primary')


def primary(result, head):
    """Check the first full-view head against the same image's recorded alarm output."""
    peak, box = head
    require(_unit(peak) and peak == result['smoke_probability']
            and result['alarm'] is (peak >= .5), 'Different primary or threshold')
    if not (result['alarm'] and result['category'] == 'alert' and result['visibility'] == 'detail'
            and not result['signal_missing'] and not result['view_changed']
            and result['observation_issue'] not in ('stale', 'frozen', 'low_detail')):
        return []
    lead = compact(result['box'])
    require(lead and lead == compact(result['follow_up_box']) and _box(box)
            and max(abs(x-y) for x, y in zip(lead, box)) < 1e-9, 'Different primary location')
    extra = confirmed(lead, peak, .5, result['other_primary'])
    return [dict(score=peak, box=lead), *extra]


def load(root):
    root = Path(root)
    folder = root / '跟踪核验'
    pins = read(folder/'lock.json', track.PINS['lock.json'])['files']
    inputs, labels, relations = (read(folder/(k+'.json'), pins[k])
                                 for k in ('inputs', 'annotations', 'pairs'))
    gateway = root / '远近烟羽同屏-1219' / 'archive'
    ledger = read(gateway/'scores.json', ARCHIVE)
    images = read(gateway/'views.json', ledger['input'])['items']
    local = root / '持续报警新增位置-1229' / 'local'
    archive = read(local/'index.json', budget.INDEX)['archive']
    records = read(local/'archive.json', archive)
    frames, photos, proposals = {}, {}, {}
    require(len(inputs) == 462, 'Different development corpus')
    for item, label, image, record in zip(inputs, labels, images, records, strict=True):
        key, meta = item['digest'], image['row']
        require(key not in frames and key == meta['id'] == meta['sha256']
                and all(label[k] == v for k, v in item.items())
                and meta['group'] == item['group'] and meta['stamp'] == item['stamp']
                and meta['camera'] == item['site'] and [meta['width'], meta['height']] == item['size']
                and label['boxes'] and all(map(_box, label['boxes'])), 'Different frame or annotations')
        jpeg = (gateway/key/'0.jpg').read_bytes()
        sha = fingerprint(jpeg)
        require(sha == image['images'][0] and record['policy'] == budget.POLICY
                and record['input'] == dict(source='archive', id=key, sha=sha,
                                            group=item['group'], stamp=item['stamp']),
                'Different photo or replay policy')
        scores = read(gateway/key/'scores.json', ledger['files'][key])
        require(scores['input'] == ledger['input'] and scores['sha'] == key, 'Detached head')
        proposals[key] = primary(record['result'], scores['views'][0][0])
        frames[key], photos[key] = label, jpeg
    track.check_pairs(frames, relations)
    return frames, photos, proposals, relations


def _selections(frames, proposals, method):
    boxes, labels = {}, {}
    for key, frame in frames.items():
        truth = frame['boxes']
        if method == 'manual':
            boxes[key] = truth
            labels[key] = {i: i for i in range(len(truth))}
        else:
            selected = proposals[key][:1] if method == 'top1' else proposals[key]
            boxes[key] = [p['box'] for p in selected]
            # For scoring only. Unmatched competitors must still reach runtime.pairs.
            labels[key] = {j: i for i, j in track.match(truth, selected).items()}
    return boxes, labels


def _transition(rows, boxes, labels, same_scene, extras):
    first = rows[0]
    a, b, dt = first['a']['digest'], first['b']['digest'], first['dt']
    after_extra = max(0, len(boxes[b])-1) if extras else 0
    counts = Counter(photo_pairs=1)
    if not 0 < dt <= track.MAX_GAP:
        counts.update(outside_photos=1, outside_after_extra=after_extra)
        counts.update('outside_same' if r['same_plume'] else 'outside_cross' for r in rows)
        return counts
    counts.update(in_window_photos=1, background_rejected=int(not same_scene),
                  after_extra=after_extra)
    wanted = {(r['a']['index'], r['b']['index']): r['same_plume'] for r in rows}
    links = runtime.pairs(boxes[a], boxes[b], dt) if same_scene else []
    accepted = set()
    for i, j in links:
        pair = labels[a].get(i), labels[b].get(j)
        accepted.add(pair)
        outcome = ('unverified' if pair not in wanted else 'correct' if wanted[pair] else 'cross_link')
        counts[outcome] += 1
        if extras and j > 0:
            counts['after_extra_'+outcome] += 1
    for (i, j), same in wanted.items():
        counts['same' if same else 'cross'] += 1
        located = i in labels[a].values() and j in labels[b].values()
        counts['same_located' if same else 'cross_located'] += int(located)
        if same and (i, j) not in accepted:
            counts['missed'] += 1
            counts['missing_box' if not located else 'background' if not same_scene else 'geometry'] += 1
    return counts


def _controls(frames, photos, selections):
    # The pinned concurrent pool consists of two views of the same Springs Fire.
    # Match every chronological cross-view pair in range, never the third witness
    # as extra information for the original same-view prediction.
    group = [k for k, f in frames.items() if f['pool'] == 'concurrent']
    counts = Counter(photo_pairs=0, compatible=0)
    for a in group:
        for b in group:
            dt = frames[b]['stamp'] - frames[a]['stamp']
            if frames[a]['site'] == frames[b]['site'] or not 0 < dt <= track.MAX_GAP:
                continue
            ok = runtime.compatible(photos[a], photos[b])
            counts.update(photo_pairs=1, compatible=int(ok))
            for name, (boxes, _) in selections.items():
                candidates = runtime.pairs(boxes[a], boxes[b], dt)
                counts[name+'_geometry'] += len(candidates)
                counts[name+'_accepted'] += len(candidates) if ok else 0
    return counts


def evaluate(frames, photos, proposals, relations):
    groups = defaultdict(list)
    for row in relations:
        groups[row['a']['digest'], row['b']['digest']].append(row)
    selections = {name: _selections(frames, proposals, name) for name in METHODS}
    report = {name: defaultdict(Counter) for name in METHODS}
    for (a, b), rows in groups.items():
        ok = rows[0]['dt'] <= track.MAX_GAP and runtime.compatible(photos[a], photos[b])
        for name, (boxes, labels) in selections.items():
            result = _transition(rows, boxes, labels, ok, name == 'primary')
            report[name][rows[0]['pool']].update(result)
            report[name]['all'].update(result)
    # Explicit zeros keep missing evidence distinct from skipped measurements.
    for pools in report.values():
        for counts in pools.values():
            for key in ('correct', 'missed', 'cross', 'cross_link', 'unverified', 'outside_same',
                        'outside_cross', 'after_extra_correct', 'after_extra_cross_link',
                        'after_extra_unverified', 'outside_after_extra'):
                counts.setdefault(key, 0)
    return dict(frames=len(frames), alarms=sum(bool(p) for p in proposals.values()),
                extra_boxes=sum(max(0, len(p)-1) for p in proposals.values()),
                max_seconds=track.MAX_GAP, methods=report,
                concurrent_wrong_view=_controls(frames, photos, selections))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate(*load(args.root)), sort_keys=True, allow_nan=False))
