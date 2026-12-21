"""Pinned development comparison. Prior-week ranks are not field fire alerts.

Run plan, predict PLAN_SHA, then score PLAN_SHA PREDICTIONS_SHA. Each 11x11 tile
has fixed grid boundaries independent of reference position. Shared tiles are
scored once. Opened Tasmanian panels are never added to acceptance statistics.
"""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import sys

from generic_agents import fire_hsd
from scripts import fire_matched_archive as history, fire_matched_rank as model
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_tas_controls import site, thermal as tas

LAND = 'dd86b582afb46100562f8d2e37bf2a037a7a7e405e38b4e240a51ed4d835a8c1'
ARCHIVE = '15e6a2019c857a65dd3ee7b79daf7b1ed677087c75515d07385970cc542d43fd'
METHODS = ('spatial', 'weekly')


def anchor(pixel):
    return tuple(6+11*((n-1)//11) for n in pixel)


def identity(slot, center):
    return digest(f'{slot}/{center[0]}/{center[1]}'.encode())


def inputs(root):
    land = verified_json(root/'陆地对照/controls.json', LAND)
    for (folder, pin), proof, panel in zip(history.panels(root), site.cloud.RESULTS,
                                          land['panels'], strict=True):
        result = verified_json(folder/'comparison.json', proof)
        old = verified_json(folder/'predictions.json', result['predictions'])
        recipe = verified_json(folder/'protocol.json', old['protocol'])
        require(recipe['source'] == pin and recipe['rules'] == json.loads(json.dumps(tas.study.rules())), 'Incompatible source')
        cases = verified_json(folder/'plan.json', pin)['cases']
        yield folder, cases, panel['rows'], result['rows'], recipe, old['manifest']


def freeze(root, dest):
    areas = {}
    for folder, cases, controls, _, _, _ in inputs(root):
        points = [(c['slot'], c['pixel']) for c in cases]
        points.extend((c['slot'], c['point']['pixel']) for c in controls)
        for slot, pixel in points:
            center = anchor(pixel)
            key = identity(slot, center)
            areas[key] = [folder.name, slot, list(center)]
    history.plan(root, dest)
    recipe = dict(tiles=areas, archive=ARCHIVE, controls=LAND, results=site.cloud.RESULTS,
                  rules=tas.study.rules(), budget=1, near_chebyshev=1,
                  code={p.name:digest(p.read_bytes()) for p in map(Path, (
                      __file__, model.__file__, history.__file__, tas.__file__, tas.backup.__file__))},
                  plan=digest((dest/'days.json').read_bytes()), acceptance=False, field_evidence=False)
    publish(dest/'tiles.json', recipe)
    return digest((dest/'tiles.json').read_bytes())


def read(folder, pins, slot, center):
    point = fire_hsd._coordinates(*center)
    segment = fire_hsd.segment_number(*point)
    blobs = []
    for filename in tas.sources(slot, segment):
        if not pins[filename]:
            return None, 'missing'
        data = (folder/filename).read_bytes()
        require(digest(data) == pins[filename], 'Changed source')
        blobs.append(data)
    satellite = 'Himawari-8' if tas.handover(slot) else 'Himawari-9'
    try:
        sample = fire_hsd.thermal_sample(*blobs, slot, satellite, *point)
    except fire_hsd.SolarInterference:
        return None, 'solar'
    require(list(sample.pixel) == list(center), 'Wrong tile')
    return sample, 'available'


def rank_tile(args):
    key, stamp, center, today, archive = args
    slot = datetime.fromisoformat(stamp)
    current, state = read(*today, slot, center)
    earlier, reasons = [], Counter()
    for before in history.history(slot):
        try:
            frame, reason = read(*archive, before, center)
        except fire_hsd.HSDValidationError:
            # Rejected historical product flags cannot become background evidence.
            # Keep today strict. File, location and digest errors still fail the run.
            reasons['rejected'] += 1
            continue
        reasons[reason] += 1
        if frame:
            earlier.append(frame)
    ranks = (model.rank(current, earlier) if current else
             {name:dict(valid=0, pixel=None, score=None) for name in METHODS})
    return key, dict(current=state, history=dict(reasons), **ranks)


def predict(root, dest, plan):
    recipe = verified_json(dest/'tiles.json', plan)
    urls = verified_json(dest/'days.json', recipe['plan'])['files']
    archive = dest/'scans', tas.checked(dest/'scans', urls, ARCHIVE)
    present = {folder.name:(folder/'scans',tas.checked(folder/'scans', rules['files'], proof))
               for folder, _, _, _, rules, proof in inputs(root)}
    tasks = [(k, t, c, present[f], archive) for k, (f,t,c) in recipe['tiles'].items()]
    with ProcessPoolExecutor(3) as pool:
        rows = dict(pool.map(rank_tile, tasks))
    require(rows.keys() == recipe['tiles'].keys(), 'Tile mismatch')
    publish(dest/'ranks.json', dict(plan=plan, rows=rows, acceptance=False, field_evidence=False))
    return digest((dest/'ranks.json').read_bytes())


def evaluate(rows, ref, pixel):
    key = identity(ref['slot'], anchor(pixel))
    item = dict(event=ref['event'], tag=ref['tag'], eligible=ref['eligible'], light=ref['light'],
                quality=ref['quality'], tile=key, target=pixel, primary=ref['primary'])
    for name in METHODS:
        pick = rows[key][name]['pixel']
        if pick is not None:
            require(anchor(pick) == anchor(pixel), 'Out of bounds')
        item[name] = None if not pick else max(abs(a-b) for a,b in zip(pick, pixel, strict=True))
    return item


def summary(items):
    valid = [i for i in items if i['eligible']]
    result = dict(total=len(items), eligible=len(valid), primary=sum(r['primary'] is True for r in valid))
    for name in METHODS:
        distances = [i[name] for i in valid if i[name] is not None]
        result[name] = dict(available=len(distances), exact=distances.count(0),
                            near=sum(d <= 1 for d in distances))
    return result


def score(root, dest, plan, pin):
    predictions = verified_json(dest/'ranks.json', pin)
    rows = predictions['rows']
    require(predictions['plan'] == plan and
            rows.keys() == verified_json(dest/'tiles.json',plan)['tiles'].keys(), 'Different run')
    panels = []
    for _, cases, controls, refs, _, _ in inputs(root):
        truth = {c['id']:c['pixel'] for c in cases}
        fires = [evaluate(rows, ref, truth[ref['event']]) for ref in refs if ref['tag']=='wildfire']
        require(len(fires)==len(truth)==len({f['event'] for f in fires}), 'Missing reference')
        other = [evaluate(rows, ref, ref['point']['pixel']) for ref in controls]
        fire_tiles = {f['tile'] for f in fires}
        separate = [c for c in other if c['tile'] not in fire_tiles]
        panel = dict(fire=summary(fires), land=summary(other), distinct_land_tiles=summary(separate),
                     rows=fires+other)
        panels.append(panel)
        print(panel['fire'], 'land', panel['land'], 'distinct', len(separate))
    budget = {m:dict(picks=sum(r[m]['pixel'] is not None for r in rows.values()),
                      cells=sum(r[m]['valid'] for r in rows.values())) for m in METHODS}
    print('tiles', len(rows), budget)
    publish(dest/'study.json',dict(predictions=pin, panels=panels, budget=budget,
                                   acceptance=False, field_evidence=False))
    print('study', digest((dest/'study.json').read_bytes()))


if __name__ == '__main__':
    parent, folder, action, *args = sys.argv[1:]
    parent, folder = Path(parent), directory(folder)
    plan = freeze(parent, folder)
    if action == 'plan':
        print('tiles', plan)
    else:
        require(args[0] == plan, 'Changed protocol')
        if action == 'predict':
            print('ranks', predict(parent, folder, plan))
        elif action == 'score':
            score(parent, folder, plan, args[1])
        else:
            raise ValueError('Unknown action')
