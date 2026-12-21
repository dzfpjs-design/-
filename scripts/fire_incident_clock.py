"""Compare response clocks for six opened IRWIN development events, without field inference."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import os
import sys

from scripts import fire_incident_units as units
from scripts import fire_blind_infer as infer
from scripts.fire_blind_infer import check, freeze

POLICY = "d08aec4a69dbfb9ca52619394018dd72fa67470270d856ab84d6f0424e730e90"
TRIAL = "442711eb40e7c172d97269a99c75a0929687e9c34da7bfe720109386111c48b4"
MANIFEST = "077ddd51451e46090a10d84e663bd901bb9d3d5112c6c70eb109fcf30d3e93ba"


def prepare(root, folder):
    check(root.is_dir() and not folder.is_symlink())
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    check(not folder.stat().st_mode & 0o077)
    proof = units.development(root)
    check((proof['registered'], proof['views'], proof['photos']) == (6, 8, 54))
    events = units.locked(root / '独立火情溯源/事件与画面.json', units.ORIGIN)['events']
    sequences = {}
    for event in events:
        for view in event['views']:
            frames = view['frames']
            group = view['group']
            seq = infer.Sequence(sha256(group.encode()).hexdigest()[:32],
                tuple(f.get('camera_stamp', f['stamp']) for f in frames),
                tuple(f['sha256'] for f in frames), root, tuple(f['path'] for f in frames))
            check(group not in sequences)
            sequences[group] = seq
    check(len({d for s in sequences.values() for d in s.hashes}) == 54)
    plan = freeze(folder/'inputs.json', dict(origin=units.ORIGIN, registry=units.REGISTRY,
        recipe=infer.recipe(False), views={g:s.identity() for g,s in sequences.items()},
        acceptance=False, field_evidence=False))
    infer.init(root)
    predictions = {g:infer.predict(s) for g,s in sequences.items()}
    freeze(folder/'predictions.json', dict(inputs=plan, predictions=predictions))
    return events, predictions



def archived(root, selected):
    """Join only by digest. Never open another image to retrieve its scores."""
    from scripts import fire_bench as bench
    from scripts.fire_incident_score import TEMPORAL
    from scripts.fire_pair_data import LABELS
    trial = root/'盲测/blind-v1'
    corpus = root/'样本库'
    omit = 'anshumand-omit_mislabeled.txt'
    excluded = set(units.read(corpus/'labels'/omit, LABELS[omit]).decode().split())
    manifest = units.locked(corpus/'manifest.json', MANIFEST)
    results = units.locked(trial/'results.json', TRIAL)
    protocol = units.locked(trial/'protocol.json', POLICY)
    vit = units.locked(trial/'temporal.json', TEMPORAL)
    check(results['complete'] and results['manifest_sha256'] == MANIFEST)
    found = {}
    for key, rows in bench.check_manifest(manifest).items():
        if not any(s['sha256'] in selected for s in rows):
            continue
        sig = bench.checksum(bench.encode([protocol, rows]))
        check(results['events'][key] == sig)
        obj = json.loads((trial/'events'/(sig+'.json')).read_bytes(), object_pairs_hook=units.unique)
        check(obj.pop('integrity') == bench.checksum(bench.encode(obj)) and obj['signature'] == sig
              and obj['event'] == key)
        for sample, score in zip(rows, obj['scores'], strict=True):
            h = sample['sha256']
            check(h == score['sha256'])
            if h not in selected:
                continue
            check(selected[h] == (sample['group'], sample['timestamp']) and h not in found)
            check(sample['group']+'/'+Path(sample['file']).stem not in excluded, 'Excluded frame')
            found[h] = {**{k:score[k] for k in bench.MODELS}, 'vit_top1':vit[h]}
    check(len(found) == 30)
    return found


def join(events, predictions, legacy):
    by_event = {}
    for e in events:
        uid = e['irwin']
        check(uid not in by_event)
        rows = by_event[uid] = []
        for v in e['views']:
            for f, p in zip(v['frames'], predictions[v['group']], strict=True):
                h = f['sha256']
                t = f.get('camera_stamp', f['stamp'])
                check(h == p['sha256'] and t == p['epoch'])
                score = dict(yolo11n=p['yolo11n']['response'], yolov8s=p['temporal']['secondary'] >= .5,
                             temporal=p['temporal']['response'], alarm=p['temporal']['alarm'],
                             smokeynet=p['smokeynet']['response'] if p['smokeynet'] else None)
                if h in legacy:
                    score.update({'legacy_'+k: x >= .5 for k,x in legacy[h].items()})
                rows.append(dict(camera=v['group'], archive_zero=v['onset'], epoch=t, sha256=h,
                                 source_stamp=f['stamp'], device_clock='camera_stamp' in f,
                                 marked=bool(f['box']), response=score, archived=legacy.get(h)))
    return by_event


def measure(rows, zero, method):
    """Missing source boxes, skipped models and a preceding score are not negatives."""
    check(rows and zero is not None)
    scores = [r for r in rows if r['response'].get(method) is not None]
    hits = [r for r in scores if r['response'][method]]
    def offset(r):
        return round(r['epoch']-zero, 3)
    def first(candidates):
        return min((offset(r) for r in candidates if offset(r) >= 0), default=None)
    result = dict(zero=zero, total=len(rows), scored=len(scores),
                  before=[offset(r) for r in hits if offset(r)<0],
                  first=first(hits), first_marked=first(r for r in hits if r['marked']))
    for key, inclusive in [('strict', False), ('inclusive', True)]:
        def inside(r):
            return 0 <= offset(r) and (offset(r) <= 60 if inclusive else offset(r) < 60)
        available = [offset(r) for r in rows if inside(r)]
        evaluated = [r for r in scores if inside(r)]
        observed = sorted({0,60,*available})
        result[key] = dict(samples=available, evaluated=len(evaluated),
                           largest_gap=max(b-a for a,b in zip(observed, observed[1:])),
                           marked=sum(r['marked'] for r in evaluated),
                           trigger=any(inside(r) for r in hits) if evaluated else None,
                           marked_trigger=any(inside(r) and r['marked'] for r in hits)
                           if any(r['marked'] for r in evaluated) else None)
    return result


def evaluate(events, records):
    table = []
    for e in events:
        rows = sorted(records[e['irwin']], key=lambda r:r['epoch'])
        shared = min(r['archive_zero'] for r in rows)
        marked = min((r['epoch'] for r in rows if r['marked']), default=None)
        discovery = datetime.fromisoformat(e['discovery']).timestamp()
        for view in [None, *e['views']]:
            samples = [r for r in rows if not view or r['camera']==view['group']]
            origin = view['onset'] if view else shared
            clocks = dict(archive=origin, shared=shared, marked=marked, discovery=discovery)
            methods = sorted({k for r in samples for k in r['response']})
            stats = {key:{k:measure(samples,t,k) for k in methods} if t is not None else None
                     for key,t in clocks.items()}
            table.append(dict(name=e['name'], dispatch=e['dispatch'], irwin=e['irwin'],
                              view=view['group'] if view else None, alternates=len(e['withheld']),
                              clocks=clocks, measures=stats))
    return table


def run(root, folder):
    events, predictions = prepare(root, folder)
    selected = {f['sha256']:(v['group'],f['stamp']) for e in events for v in e['views'] for f in v['frames']}
    records = join(events, predictions, archived(root, selected))
    data = dict(acceptance=False, field_evidence=False, independent_verified=0, events=records,
                comparison=evaluate(events, records))
    return freeze(folder/'comparison.json', data)


if __name__ == '__main__':
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
