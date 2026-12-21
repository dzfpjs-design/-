"""Freeze native AHI line-clock selection before any temperature comparisons."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

from generic_agents import fire_hsd
from scripts import fire_nsw_compare as study, fire_nsw_handover as h08
from scripts import fire_tas_cloud as cloud, fire_tas_controls as land, fire_tas_replay as tas
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

STEP = timedelta(minutes=10)
CLOCKS = ('observed_at', 'observed13_at')
PARTS = ('development', 'later', '塔州极轨', '塔州同次')
FLAGS = dict(acceptance=False, field_evidence=False)


def parse(text):
    t = datetime.fromisoformat(text)
    require(t.utcoffset() == timedelta(0), 'UTC required')
    return t


def clocks(frame, slot):
    values = [frame.get(k) for k in CLOCKS]
    if not all(values):
        return None
    a, b = map(parse, values)
    require(all(slot <= t < slot + STEP for t in (a, b))
            and abs(a-b) <= timedelta(seconds=60), 'Inconsistent scan clocks')
    return values


def choose(polar, current, previous):
    """Use only two pairs of UTC timestamps. Minimize worst distance to minute centre."""
    start = parse(polar)
    require(start.second == start.microsecond == 0, 'Expected minute reference')
    eligible = []
    for rank, pair in enumerate((previous, current)):
        if pair is None:
            continue
        a, b = [parse(t)-start for t in pair]
        if all(timedelta(seconds=-300) <= d <= timedelta(seconds=360) for d in (a,b)):
            eligible.append((max(abs(t-timedelta(seconds=30)) for t in (a,b)), rank))
    return ('previous', 'current')[min(eligible)[1]] if eligible else None


def catalog(nsw, tasmania):
    """Load pinned observations. H08 replaces the specific H09 gaps only once."""
    rules = json.loads(json.dumps(study.rules()))
    require(verified_json(nsw/'rules.json', h08.review.RECIPE) == rules, 'Changed rules')
    for part in PARTS[:2]:
        result = verified_json(nsw/part/'comparison.json', h08.review.RESULTS[part])
        base = verified_json(nsw/part/'predictions.json', result['prediction'])
        refs = {r['key']:r for r in result['outcomes']}
        raw = base['records']
        require(base['recipe'] == h08.review.RECIPE and base['part'] == part
                and len(refs) == len(result['outcomes']), 'NSW lineage')
        switched = set()
        if part == 'later':
            backup = verified_json(nsw/'handover/results.json', h08.review.HANDOVER)
            changes = {r['key']:r for r in backup['outcomes']}
            require(set(changes) == {row['key'] for row, _ in h08.plan(nsw)}
                    and len(changes) == len(backup['outcomes']), 'Changed H08 panel')
            switched = set(changes)
            refs.update(changes)
            raw.update(changes)
        yield part, study.archive.samples(nsw, part), refs, raw, switched
    for part, origin, pin in zip(PARTS[2:], land.COHORTS, cloud.RESULTS, strict=True):
        folder = tasmania/part
        result = verified_json(folder/'comparison.json', pin)
        base = verified_json(folder/'predictions.json', result['predictions'])
        protocol = verified_json(folder/'protocol.json', base['protocol'])
        require(protocol['source'] == origin and protocol['rules'] == rules, 'Tasmania lineage')
        refs = {r['key']:r for r in result['rows']}
        require(len(refs) == len(result['rows']), 'Repeated Tasmanian observation')
        switched = {k for k,r in refs.items() if r['satellite']=='Himawari-8'}
        yield part, verified_json(folder/'plan.json', origin)['cases'], refs, base['rows'], switched


def select(cases, raw, switched):
    decisions, urls = {}, {}
    for case in cases:
        slot = parse(case['slot'])
        require(slot.minute % 10 == slot.second == slot.microsecond == 0, 'Invalid nominal slot')
        for item in (case, case.get('control')):
            if not item:
                continue
            x,y = item['pixel']
            segment = case['segment']
            point = fire_hsd._coordinates(x,y)
            require(y == case['pixel'][1] and fire_hsd._pixel(*point) == (x,y)
                    and fire_hsd._pixel(item['lat'], item['lon']) == (x,y)
                    and fire_hsd.segment_number(*point) == segment, 'Reference geometry')
            key = digest(f'{case["slot"]}/{x}/{y}'.encode())
            require(key not in decisions and raw[key]['key'] == key, 'Repeated or wrong pixel')
            now = clocks(raw[key]['current'],slot)
            before = clocks(raw[key]['previous'],slot-STEP)
            sat = 'Himawari-8' if key in switched else 'Himawari-9'
            if item is case:
                row = now, before, sat
            require(row == (now,before,sat), 'Control not on same scan line')
            picked = choose(case['polar'], now, before)
            prior = None
            if picked == 'previous' and tas.handover(slot-2*STEP) == (key in switched):
                prior = (slot-2*STEP).isoformat()
                urls.update(tas.sources(parse(prior), segment))
            decisions[key] = dict(current=now, previous=before, selected=picked, polar=case['polar'],
                                  slot=case['slot'], pixel=[x,y], satellite=sat, extra=prior)
    require(decisions.keys() == raw.keys(), 'Unexpected panel keys')
    return decisions,urls


def freeze(nsw, tasmania, output):
    choices, files = {}, {}
    for part, cases, refs, raw, switched in catalog(nsw, tasmania):
        require(refs.keys()==raw.keys(), 'Unmatched inputs')
        choices[part], needed = select(cases, raw, switched)
        files.update(needed)
    pins = dict(nsw=h08.review.RESULTS, handover=h08.review.HANDOVER, tasmania=cloud.RESULTS)
    plan = dict(choices=choices, files=files, sources=pins,
                code=digest(Path(__file__).read_bytes()), **FLAGS)
    publish(output/'clocks.json', plan)
    return digest((output/'clocks.json').read_bytes())


def fetch(output, pin):
    files = verified_json(output/'clocks.json', pin)['files']
    folder = directory(output/'scans')
    manifest = h08.acquire(folder, files)
    verified = tas.checked(folder, files, manifest)
    print('scans', manifest, 'files', len(files), 'missing', sum(v is None for v in verified.values()))


if __name__ == '__main__':
    command, first, second, dest, *args = sys.argv[1:]
    root = directory(dest)
    sha = freeze(Path(first), Path(second), root)
    if command == 'plan':
        print('plan', sha)
    elif command == 'fetch':
        require(args == [sha], 'Replaced selection')
        fetch(root, sha)
    else:
        raise ValueError('Use plan or fetch')
