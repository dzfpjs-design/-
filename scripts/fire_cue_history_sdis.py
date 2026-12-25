"""Retrospective Pyro-SDIS fixed-view audit. No workstation alerts or live camera decisions.

The publisher supplied no disposition timestamps. An earlier no-smoke image simulates
a previously verified observation, not a record that staff had already reviewed it.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import os
from pathlib import Path

from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_canopy_stills import SOURCES, TARGETS
from scripts.fire_onset import fingerprint, read, require
from scripts.fire_onset_rank import iou

EXTERNAL = '连续疑点与重复处置-0401/external'
PREDICTIONS = '21eea4d8a96a0bdeac4a4de11f20ea8bbe8a435e6d5b5d71c8dca88d7b15860b'
PLAN = '849d9eb63da3eca53d10d18caf16604277da035923b28c91bf01fd4138758624'
REVISION = 'ebfc02d0cba7f7dfe0623d13bcf0f0aa8a38e3ee'
FILES = {'外部干扰/manifest': SOURCES['外部干扰/manifest'],
         '同源复测/inputs': SOURCES['同源复测/inputs'],
         '同源复测/labels': TARGETS['同源复测/labels']}
SCORE, OVERLAP = .5, .4
ROUTES = ('primary', 'confirmed_crop', 'secondary_only', 'no_cue')


def locked_file(root, relative):
    path = root / relative
    require(path.is_relative_to(root) and path.resolve() == path and path.is_file(),
            'Missing or redirected archive file')
    return path


def original(root, frame):
    raw = locked_file(root, frame['file']).read_bytes()
    require(fingerprint(raw) == frame['key'], 'Changed original')
    return raw


def selection(prediction):
    """Only one query per frame. Historical anchors use raw detector scores only."""
    p, q = prediction['primary'], prediction['secondary']
    require(_unit(p) and _unit(q) and (p < SCORE or _box(prediction['primary_box']))
            and (q < SCORE or _box(prediction['anchor'])), 'Missing detector result')
    if p >= SCORE:
        return 'primary', prediction['primary_box']
    trial = prediction['crop']
    if trial and trial['confirmed']:
        require(q >= SCORE and _unit(trial['score']) and trial['score'] >= SCORE
                and _box(trial['box']) and iou(trial['box'], prediction['anchor']) >= OVERLAP,
                'Invalid crop confirmation')
        return 'confirmed_crop', trial['box']
    if q >= SCORE:
        return 'secondary_only', prediction['anchor']
    return 'no_cue', None


def frame(row, pred, folder):
    hard = folder == '外部干扰'
    if hard:
        require(row['label_basis'] == 'publisher_confirmed_no_smoke_v2_false_positive'
                and row['truth'] == 0, 'Unverified negative')
    boxes = [] if hard else row['boxes']
    require(row['origin'] == 'pyronear/pyro-sdis' and row['revision'] == REVISION
            and row['sha256'] == pred['key'] and row['site'] == row['partner']+'_'+row['view'].rsplit('-', 1)[0]
            and type(row['truth']) is int and row['truth'] == int(bool(boxes)) and all(map(_box, boxes)),
            'Inconsistent image or label')
    when = datetime.strptime(row['source_time'], '%Y-%m-%dT%H-%M-%S')
    require(when.date().isoformat() == row['source_date'] and row['timezone'] is None
            and row['time_basis'] == 'source_wall_clock_unknown_offset'
            and (when-datetime(1970, 1, 1)).total_seconds() == row['timestamp'], 'Ambiguous time')
    route, box = selection(pred)
    return dict(**pred, file=folder+'/'+row['file'], partner=row['partner'], site=row['site'],
                view=row['view'], source_time=row['source_time'], date=row['source_date'],
                timestamp=row['timestamp'], part=row.get('split', 'hard'),
                label='smoke' if boxes else 'clear', truth=boxes, route=route, box=box,
                located=any(iou(box, target) >= .5 for target in boxes))


def records(root):
    data = {name:read(locked_file(root, name+'.json'), pin) for name, pin in FILES.items()}
    hard = data['外部干扰/manifest']
    paired = data['同源复测/inputs']
    labels = {r['sha256']:r for r in data['同源复测/labels']}
    require(len(hard) == 681 and len(paired) == len(labels) == 428, 'Incomplete sources')
    keys = {r['sha256'] for r in hard+paired}
    require(len(keys) == 1109 and {r['sha256'] for r in paired} == labels.keys(), 'Duplicate or missing inputs')
    external = read(locked_file(root, EXTERNAL+'/predictions.json'), PREDICTIONS)
    require(external['plan'] == PLAN, 'Changed prediction plan')
    # Select only the pinned Pyro-SDIS keys. No video frames, US archive or additional collections.
    selected = [p for p in external['rows'] if p['key'] in keys]
    pred = {p['key']:p for p in selected}
    require(len(selected) == len(keys) and pred.keys() == keys, 'Missing or duplicate predictions')
    frames = [frame(r, pred[r['sha256']], '外部干扰') for r in hard]
    for row in paired:
        label = labels[row['sha256']]
        require(all(row[k] == label[k] for k in ('file','group','split')), 'Mismatched pairing')
        frames.append(frame({**row, **label}, pred[row['sha256']], '同源复测'))
    require(Counter(f['label'] for f in frames) == dict(clear=712, smoke=397), 'Changed reference coverage')
    for item in frames:
        original(root, item)
    return frames


def background(root, current, previous):
    from scripts.fire_matched import geometry
    from scripts.fire_matched_check import compare
    a, b = original(root, current), original(root, previous)
    return dict(orb=geometry(a, b), sift=compare(a, b))


def check(current, past, compare):
    """Compare only previously captured confirmed negatives from this exact view."""
    now = current['timestamp']
    clear = [f for f in past if f['label'] == 'clear']
    earlier = [f for f in clear if f['date'] < current['date']]
    previous = [f for f in earlier if f['route'] != 'no_cue']
    hits = []
    if current['box']:
        for old in clear:
            p = iou(current['box'], old['primary_box']) if old['primary'] >= SCORE else None
            q = iou(current['box'], old['anchor']) if old['secondary'] >= SCORE else None
            best = max(p or 0, q or 0)
            if best < OVERLAP:
                continue
            result = compare(current, old)
            hits.append(dict(**old, seconds_before=now-old['timestamp'], primary_iou=p,
                             secondary_iou=q, overlap=best, **result,
                             aligned=result['orb'] and result['sift']['status'] == 'close'))
    cross = [h for h in hits if h['date'] < current['date']]
    dates = sorted({h['date'] for h in cross if h['aligned']})
    return dict(current=current, history=hits, distinct_days=len(dates), aligned_dates=dates,
                total_earlier=len(past), prior_clear=len(clear), prior_cross_day_clear=len(earlier),
                prior_cross_day_cues=len(previous), same_day_hits=len(hits)-len(cross),
                cross_day_hits=len(cross), cross_day_orb=sum(h['orb'] for h in cross),
                cross_day_sift=sum(h['sift']['status'] == 'close' for h in cross),
                cross_day_both=sum(h['aligned'] for h in cross),
                nearest_seconds=now-past[-1]['timestamp'] if past else None,
                nearest_clear_seconds=now-clear[-1]['timestamp'] if clear else None)


def cases(frames, compare):
    seen = defaultdict(list)
    output = []
    for item in sorted(frames, key=lambda c:(c['timestamp'], c['key'])):
        past = seen[item['partner'], item['site'], item['view']]
        require(not past or item['timestamp'] > past[-1]['timestamp'], 'Ambiguous same-view capture')
        output.append(check(item, past, compare))
        past.append(item)
    return output


def metrics(items):
    prior = [c for c in items if c['nearest_clear_seconds'] is not None]
    result = dict(frames=len(items), located=sum(c['current']['located'] for c in items),
                  clear_within_60s=sum(c['nearest_clear_seconds'] <= 60 for c in prior),
                  clear_within_15min=sum(c['nearest_clear_seconds'] <= 900 for c in prior),
                  clear_within_24h=sum(c['nearest_clear_seconds'] <= 86400 for c in prior),
                  two_prior_dates=sum(c['distinct_days'] >= 2 for c in items),
                  located_with_history=sum(c['current']['located'] and bool(c['distinct_days']) for c in items))
    for name in ('total_earlier', 'prior_clear', 'prior_cross_day_clear', 'prior_cross_day_cues',
                 'same_day_hits', 'cross_day_hits', 'cross_day_orb', 'cross_day_sift', 'cross_day_both'):
        result[name] = sum(bool(c[name]) for c in items)
    return result


def summary(items):
    report = {}
    for label in ('clear', 'smoke'):
        rows = [c for c in items if c['current']['label'] == label]
        report[label] = dict(all=metrics(rows), **{
            route:metrics([c for c in rows if c['current']['route'] == route]) for route in ROUTES})
    return report


def run(root, out):
    import cv2
    from scripts.fire_blind_infer import freeze
    from scripts.fire_blind_server import private_folder
    root = root.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_folder(out)
    for name in ('replay.json','report.json'):
        path = out/name
        require(not path.is_symlink() and (not path.exists() or (
            path.is_file() and path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077)),
            'Unsafe output')
    cv2.setNumThreads(1)
    frames = records(root)
    results = cases(frames, lambda a,b: background(root, a, b))
    provenance = dict(revision=REVISION, documents=FILES, predictions=PREDICTIONS, plan=PLAN,
                      script=fingerprint(Path(__file__).read_bytes()), opencv=cv2.__version__,
                      source_clock='source_wall_clock_unknown_offset', detector_score=SCORE,
                      overlap=OVERLAP, prior='earlier_publisher_clear_with_raw_detector_box',
                      alignment='orb_and_sift_close', current='primary_then_confirmed_crop_then_secondary',
                      historical_disposition_time_known=False, workstation_match=False,
                      field_evidence=False, training=False, acceptance=False)
    pin = freeze(out/'replay.json', dict(**provenance, cases=results))
    report = dict(**provenance, replay=pin, frames=len(results),
                  views=len({(f['site'], f['view']) for f in frames}), by_label=summary(results))
    print(freeze(out/'report.json', report))
    for label, rows in report['by_label'].items():
        for name, m in rows.items():
            print(label, name, {k:m[k] for k in ('frames','prior_cross_day_cues','cross_day_hits',
                                                  'cross_day_both','two_prior_dates')})
    return report


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('out', type=Path)
    args = cli.parse_args()
    os.umask(0o077)
    run(args.root, args.out)
