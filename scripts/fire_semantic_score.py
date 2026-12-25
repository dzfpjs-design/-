"""Score frozen image/context predictions. Open development cohorts only, no live writes."""
import argparse
import math
import os
from pathlib import Path

from scripts import fire_semantic_probe as probe
from scripts.fire_semantic_inputs import digest, load, require, store
from scripts.fire_stream_gaps import iou

METHODS = ('primary', 'primary_plus', 'temporal', 'temporal_plus')
BOUNDARY = dict(acceptance=False, field_evidence=False, model_release=False,
                automated_action=False, new_independent_fires=0)


def evidence(views, crop):
    require(isinstance(views, list) and len(views) == 1 + int(crop), 'Missing or extra context')
    margins, strongest = [], []
    for logits in views:
        n = len(probe.SMOKE)
        require(isinstance(logits, list) and len(logits) == n + len(probe.ALTERNATIVES)
                and all(type(x) is float and math.isfinite(x) for x in logits), 'Invalid prediction')
        smoke = max(logits[:n])
        strongest.append(smoke)
        margins.append(smoke - max(logits[n:]))
    return dict(absolute=min(strongest), margin=min(margins),
                positive=min(strongest) > probe.RULES['absolute'] and min(margins) > probe.RULES['margin'])


def predictions(work, requests, seal):
    folder = work/'scores'
    index = load(folder/'index.json', seal)
    pin = index['plan']
    plan = load(folder/'plan.json', pin)
    expected = dict(model=probe.MODEL, revision=probe.REVISION, files=probe.FILES,
                    input=probe.INPUT, policy=probe.RULES, prompts=list(probe.SMOKE + probe.ALTERNATIVES),
                    block=probe.BLOCK, code=digest(Path(probe.__file__).read_bytes()))
    require(all(plan.get(k) == v for k, v in expected.items()), 'Wrong model, inputs or policy')
    keys, scores = sorted(requests), {}
    parts = {f'{i:05d}.json':keys[i:i+probe.BLOCK] for i in range(0, len(keys), probe.BLOCK)}
    require(index['files'].keys() == parts.keys(), 'Incomplete prediction ledger')
    read = infer = 0.
    for name, batch in parts.items():
        packet = load(folder/name, index['files'][name])
        require(packet['plan'] == pin and [row['key'] for row in packet['rows']] == batch,
                'Stale, missing or reordered predictions')
        for row in packet['rows']:
            key = row['key']
            scores[key] = evidence(row['logits'], bool(requests[key]['crop']))
        for k in ('read_ms', 'infer_ms'):
            require(type(packet[k]) is float and math.isfinite(packet[k]) and packet[k] >= 0, 'Bad timing')
        read += packet['read_ms']
        infer += packet['infer_ms']
    return scores, dict(plan=pin, seal=seal, requests=len(scores), crops=sum(bool(v['crop']) for v in
                        requests.values()), read_ms=read, infer_ms=infer, versions=plan['versions'],
                        device=plan['device'], batch=plan['batch'])


def decide(row, score):
    policy = probe.RULES
    primary = row['primary'] >= policy['detector']
    weak = row['primary'] >= policy['weak'] or row['secondary'] >= policy['secondary']
    extra = weak and score['positive']
    out = dict(primary=primary, primary_plus=primary or extra)
    if 'temporal' in row:
        require(type(row['temporal']) is bool and (not primary or row['temporal']), 'Invalid temporal alarm')
        out.update(temporal=row['temporal'], temporal_plus=row['temporal'] or extra)
    return out


def control(rows, flags):
    require(rows and len(rows) == len(flags), 'Missing controls')
    result = dict(frames=len(rows), **{m:sum(f[m] for f in flags) for m in flags[0]})
    if 'stamp' in rows[0]:
        times = [r['stamp'] for r in rows]
        require(len(set(times)) == len(times), 'Repeated control exposure')
        result['periods'] = {}
        for m in flags[0]:
            hits = sorted(t for t,f in zip(times, flags, strict=True) if f[m])
            result['periods'][m] = int(bool(hits))+sum(b-a>300 for a,b in zip(hits,hits[1:]))
    return result


def endpoint(rows, flags, meta, crop):
    require(len(rows) == len(flags) and rows, 'Missing onset frames')
    stamps = [r['stamp'] for r in rows]
    h = meta['human']
    require(stamps == sorted(set(stamps)) and h['group_first'] <= h['L'] < h['R'] <= h['group_last']
            and all(t in stamps for t in (h['group_first'],h['L'],h['R'],h['group_last']))
            and all(r['stamp'] - h['R'] == r['onset'] and r['stamp'] - h['L'] == r['before']
                    for r in rows), 'Bad camera clock')
    at = stamps.index(h['R'])
    result = {}
    short = h['R']-h['L'] <= 60
    conflict = bool(meta.get('left_refs'))
    for method in METHODS:
        hits = [t for t, f in zip(stamps, flags, strict=True) if f[method]]
        prior = any(t < h['R'] for t in hits)
        hit = flags[at][method]
        # Never move an existing box to improve its score. A full-view-only hint has no location.
        box = meta['temporal'] if method.startswith('temporal') and flags[at]['temporal'] else crop
        localized = bool(hit and box and any(iou(box, ref) >= .5 for ref in meta['refs']))
        within = any(h['R'] <= t <= min(h['R']+60, h['group_last']) for t in hits)
        result[method] = dict(at_r=hit, prior=prior, by_r60=within, clean_r60=within and not prior,
                              at_r_iou50=localized, at_r_no_box=hit and not box,
                              clean_at_r=hit and not prior, clean_iou50=localized and not prior,
                              short_clean_iou50=localized and not prior and short,
                              clear_left_short_iou50=localized and not prior and short and not conflict,
                              prior_clear=any(t <= h['L'] for t in hits))
    return dict(split=rows[at]['split'], labelled=bool(meta['refs']), short=short,
                left_marked=conflict, methods=result)


def annotations(root, cases, requests):
    from scripts import fire_cite_window as cite
    tables = cite.opened(root/'首烟与连续值守实测-0130/人工核验')
    refs = cite.annotations(root/'同机位连续观测与火场时延-0213/端点标注', tables)
    data = {}
    for k, (record, images, values, _) in tables.items():
        key = 'camera/'+k
        rows = cases[key]
        for row, im, vote in zip(rows, images, values, strict=True):
            require(requests[row['id']]['sha'] == im['sha256'] and row['primary'] == vote['yolo11n']['score']
                    and (row['primary'] >= probe.RULES['detector']) is vote['yolo11n']['response']
                    and row['temporal'] is vote['temporal']['response'], 'Different camera baseline')
        if record['role'] == 'onset':
            h = record['human']
            i = [r['stamp'] for r in rows].index(h['R'])
            data[key] = dict(human=h, refs=refs[k]['R'], left_refs=refs[k]['L'],
                             temporal=values[i]['temporal']['box'])
    require(len(data) == 109, 'Incomplete onset records')
    return data


def summarize(group):
    return dict(total=len(group), labelled=sum(r['labelled'] for r in group),
                short_labelled=sum(r['labelled'] and r['short'] for r in group),
                clear_left_short_labelled=sum(r['labelled'] and r['short'] and not r['left_marked']
                                              for r in group),
                methods={m:{k:sum(r['methods'][m][k] for r in group) for k in group[0]['methods'][m]}
                         for m in METHODS})


def ranking(positive, negatives):
    # Descriptive only. Equal ranks share credit, including every tie at the review cutoff.
    pairs = len(positive)*len(negatives)
    require(pairs, 'Missing comparison group')
    wins = sum((a > b) + .5*(a == b) for a in positive for b in negatives)
    limit = min(50, len(positive)+len(negatives))
    threshold = sorted(positive + negatives, reverse=True)[limit-1]
    return dict(auc=wins/pairs, positives=len(positive), negatives=len(negatives),
                selected=sum(x >= threshold for x in positive + negatives),
                selected_positive=sum(x >= threshold for x in positive))


def evaluate(cases, requests, scores, meta, *, text_ranking=True):
    used, response, controls, masks, joins = set(), {}, {}, {}, {}
    first, negatives = [], []
    for name, rows in cases.items():
        group, label = name.split('/')
        used.update(row['id'] for row in rows)
        flags = [decide(row, scores[row['id']]) for row in rows]
        if group == 'camera' and name in meta:
            onset, = [r for r in rows if r['onset'] == 0]
            first.append(onset)
            response[name] = endpoint(rows, flags, meta[name], requests[onset['id']]['crop'])
        elif group == 'mask':
            positive = [i for i, row in enumerate(rows) if row['smoke']]
            require([r['frame'] for r in rows] == sorted({r['frame'] for r in rows}), 'Mask clock error')
            if label == 'NoSmoke1':
                require(not positive, 'Conflicting control mask')
                controls[name] = control(rows, flags)
            else:
                masks[name] = {k:control([rows[i] for i in subset], [flags[i] for i in subset])
                               for k,subset in [('marked',positive), ('first_three',positive[:3])]}
                masks[name]['unmarked'] = len(rows)-len(positive)
        elif group == 'joins':
            frames = {'pos13':{85}, 'neg07':{94,95}, 'neg02':{347}}[label]
            checks = {str(r['frame']):dict(f, **scores[r['id']]) for r,f in zip(rows, flags, strict=True)
                      if r['frame'] in frames}
            require(len(checks) == len(frames), 'Missing selected exposure')
            joins[name] = dict(sampled=control(rows, flags), focus=checks)
        else:
            require(group in ('hard','days') or (group == 'camera' and all(r['onset'] is None
                    for r in rows)), 'Unmatched camera label')
            if group == 'hard':
                negatives.extend(rows)
            controls[name] = control(rows, flags)
    require(used == scores.keys() == requests.keys() and response.keys() == meta.keys(),
            'Unmatched predictions')
    summary = {k:summarize([r for r in response.values() if k == 'all' or r['split'] == k])
               for k in ('all', 'train', 'val')}
    no_smoke = [v for k,v in controls.items() if k.startswith('camera/')]
    clear = dict(frames=sum(v['frames'] for v in no_smoke), sequences=len(no_smoke),
                 methods={m:dict(frames=sum(v[m] for v in no_smoke), sequences=sum(v[m]>0 for v in no_smoke),
                                 periods=sum(v['periods'][m] for v in no_smoke))
                          for m in METHODS})
    rank = {k:ranking([fn(r) for r in first], [fn(r) for r in negatives])
            for k,fn in [('primary',lambda r:r['primary']), ('secondary',lambda r:r['secondary']),
                         ('margin',lambda r:scores[r['id']]['margin']),
                         ('absolute',lambda r:scores[r['id']]['absolute'])]} if text_ranking else {}
    return dict(onset=summary, detail=response, clear=clear, controls=controls, masks=masks, joins=joins,
                ranking=rank, boundary=BOUNDARY)


def run(root, work, seal):
    requests = load(work/'requests.json', probe.INPUT)
    reference = load(work/'reference.json', probe.LABEL)
    require(reference['input'] == probe.INPUT, 'Wrong reference')
    scores, info = predictions(work, requests, seal)
    cases = reference['cases']
    data = evaluate(cases, requests, scores, annotations(root, cases, requests))
    data.update(info=info, reference=probe.LABEL, evaluator=digest(Path(__file__).read_bytes()))
    print('scored', store(work/'text-result.json', data))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('--seal', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(), args.work.resolve(), args.seal)
