"""Score the first sample burst for every possible join in the already open archive.

This is an upper bound before visibility checks and duplicate exclusion. No fire labels
are inferred at individual frames. Different joins are not independent events.
"""
import argparse
from bisect import bisect_left
from collections import Counter
from fractions import Fraction
from math import ceil
import json
from pathlib import Path

from generic_agents.fire_wide_sequence import agrees, measure, supported
from generic_agents.smoke_sequence import _unit
from scripts.fire_alert_video import checked, save
from scripts.fire_wire_probe import source


def evaluate(rows, unit):
    # Use the next available exposure, including on irregular source clocks.
    # Never use frames before a reader joined or extend a short tail by looping.
    step = ceil(Fraction(1,4) / unit)
    times = [r['pts'] for r in rows]
    following = [bisect_left(times,t+step) for t in times]
    frames = [dict(r, us=round((r['pts']-times[0])*unit*1_000_000)) for r in rows]
    counts = Counter()
    starts = []
    later = [False] * len(rows)
    for i in reversed(range(len(rows))):
        later[i] = rows[i]['primary'] >= .5 or following[i] < len(rows) and later[following[i]]
    for i in range(len(rows)):
        burst, k = [], i
        while k<len(rows) and len(burst)<5:
            burst.append(frames[k])
            k=following[k]
        if len(burst)<5:
            counts['short'] += 1
            continue
        counts['joins'] += 1
        counts['primary_to_end'] += int(later[i])
        if any(r['primary']>=.5 for r in burst):
            counts['primary_first'] += 1
            continue
        possible = [j for j,r in enumerate(burst) if r['primary'] >= .2 or r['secondary'] >= .5]
        if not possible:
            continue
        counts['weak_first'] += 1
        j = max(possible, key=lambda j:(burst[j]['primary'], j))
        r = burst[j]
        if r['primary'] >= .4 and agrees(r['primary'],r['secondary'],r['box'],r['secondary_box']):
            counts['wide_peak'] += 1
            if not later[i]:
                counts['peak_without_primary'] += 1
            if supported(burst,j):
                counts['backed'] += 1
                if not later[i]:
                    counts['backed_without_primary'] += 1
        if measure(burst,j):
            counts['sequence'] += 1
            if not later[i]:
                counts['sequence_without_primary'] += 1
            starts.append(i)
    return dict(counts=dict(counts), starts=starts, step=step)


def videos(folder):
    from scripts.fire_interval_replay import LOCKS
    from scripts.fire_bench import PRIMARY, SECONDARY
    from scripts.fire_repeat_evidence import END

    pins = {}
    for filename, pin in LOCKS.items():
        block = json.loads(checked(folder/filename,pin))
        if set(block) & set(pins):
            raise ValueError('Duplicate score archive')
        pins.update(block)
    expected = {f'{side}{i:02d}/{format}' for side,n in [('pos',13),('neg',9)]
                for i in range(1,n+1) for format in ('source','relay')}
    if set(pins) != expected:
        raise ValueError('Wrong video collection')
    clips, totals = {}, {}
    for key, pin in sorted(pins.items()):
        name, kind = key.split('/')
        entry, _, times = source(folder.parent/'FIRESENSE', name)
        data = json.loads(checked(folder/key/'result.json',pin))
        plan = json.loads(checked(folder/key/'plan.json',data['plan']))
        rows = data['rows']
        if ((plan['primary'],plan['secondary'],plan['threshold']) != (PRIMARY,SECONDARY,.5)
                or entry['sha256'] != data['key'] or [r['pts'] for r in rows] != times
                or any(r['frame'] != i or not _unit(r['primary']) or not _unit(r['secondary'])
                       for i,r in enumerate(rows))):
            raise ValueError('Model, source or timing mismatch')
        clips[key] = evaluate(rows[:END.get(name)], Fraction(entry['time_base']))
        totals.setdefault(kind+'/'+name[:3],Counter()).update(clips[key]['counts'])
    return dict(ledgers=LOCKS, totals=totals, clips=clips, field=False, acceptance=False)


def pressure(rows, aux):
    # These are separated stills, never a video burst. Check just the
    # per-frame admission conditions, without inventing sub-second timings.
    hits = [r for r in rows if agrees(r['primary'], r['secondary'], r['box'], r[aux])]
    return dict(stills=len(rows), primary=sum(r['primary']>=.5 for r in rows),
                agrees=len(hits), peaks=sum(r['primary']>=.4 for r in hits))


def controls(root):
    from scripts.fire_continuity_controls import REFERENCE
    from scripts.fire_codec_baseline import ARCHIVE
    base = root/'连续视频/网关逐帧复核/stills'
    index = json.loads(checked(base/'sealed.json',ARCHIVE))
    plan = json.loads(checked(base/'plan.json',index['plan']))
    days = {key for name,key in plan['images'] if name.startswith('连续值守对照/')}
    checks = {}
    for f, h in sorted(index['parts'].items()):
        if Path(f).name != f:
            raise ValueError('Unexpected block name')
        block = json.loads(checked(base/f,h))
        if block['plan'] != index['plan']:
            raise ValueError('Wrong capture plan')
        for row in block['rows']:
            if row['key'] in days:
                if row['key'] in checks:
                    raise ValueError('Duplicated camera-day still')
                checks[row['key']] = row
    if len(days)!=2880 or set(checks)!=days:
        raise ValueError('Incomplete camera days')
    folder = root/'独立首烟时序-1219/fog_v2/normal'
    ledger = json.loads(checked(folder/'index.json', REFERENCE))
    samples = []
    for f, h in sorted(ledger['files'].items()):
        if Path(f).name != f:
            raise ValueError('Unexpected control name')
        block = json.loads(checked(folder/f,h))
        if block['method']!=ledger['method'] or len(block['rows'])!=180:
            raise ValueError('Wrong control')
        samples.extend(block['rows'])
    if len(samples)!=3600:
        raise ValueError('Incomplete controls')
    return dict(camera_days=pressure(checks.values(),'secondary_box'), gwfp=pressure(samples,'other'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('video', type=Path)
    parser.add_argument('controls', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = videos(args.video)
    result['single_frame_controls'] = controls(args.controls)
    print(save(args.output,result))
    print(json.dumps([result['totals'],result['single_frame_controls']]))
