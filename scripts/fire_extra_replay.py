"""Locked forward-only new-view replay. No onset, incident ID or label input."""
import argparse
from collections import deque
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path
from time import perf_counter

from generic_agents.fire_visibility import inspect_frames
from generic_agents.fire_watch_focus import location, review_cue
from scripts import fire_bench as bench, fire_bench_report as seq, fire_extra_rule as rule
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

PINS = dict(new='52c2fee3801d9f0009a90c9c086f4bba82b506371d2e1629d25ea446b8ec8e2d',
            days='104e7abd82319b17ebe36ecaaac54aa384f444a1ce16c9a41eb8a0f2493eafde')


def method(part):
    return dict(index=PINS[part], models=[bench.PRIMARY, bench.SECONDARY, bench.CANDIDATE, seq.TEMPORAL_MODEL],
                temporal=seq.TEMPORAL_CODE, threshold=.5, warmup=32,
                files={p.name: digest(p.read_bytes()) for p in (Path(__file__), Path(rule.__file__),
                       Path(bench.__file__), Path(seq.__file__))})


def batches(folder, part):
    records = json.loads(checked(folder/'index.json', PINS[part]))['items']
    for stream, group in groupby(records, key=lambda item: item['stream']):
        rows = list(group)
        require(all(a['stamp'] < b['stamp'] for a, b in zip(rows, rows[1:])), 'Noncausal sequence')
        for start in range(0, len(rows), 240):
            # Rebuild the full detector history and ViT prefix at every resume boundary.
            yield rows[max(0, start-32):start], rows[start:start+240]


def score(net, third, temporal, folder, block):
    net._history.clear()
    tube = deque(maxlen=20)
    history = deque(maxlen=32)
    rows = []
    for sample in block:
        stamp, stream = sample['stamp'], sample['stream']
        target = folder/sample['key']
        meta = json.loads(checked(target/'image.json', sample['pin']))
        require(meta['key'] == sample['key'], 'Image mismatch')
        normal, alt = [checked(target/(k+'.jpg'), meta['images'][k]['sha']) for k in ('normal', 'primary')]
        when = datetime.fromtimestamp(stamp, timezone.utc)
        begin = perf_counter()
        output = net.analyze(normal, captured_at=when, scope_id='archive', source_id=stream,
                             view_id=stream, threshold=.5)
        res, = inspect_frames([output], [(when, normal)])
        require(res['secondary_score'] is not None, 'Missing detector')
        cue = location(res, .5)
        good = (res['visibility'] == 'detail' and not res.get('signal_missing') and not res.get('view_changed')
                and res.get('observation_issue') not in ('frozen', 'low_detail', 'stale'))
        weak = res['category'] == 'weak'
        if not cue and good and weak:
            cue = review_cue(dict(res, threshold=.5))
        base = dict(stamp=stamp, stream=stream, key=sample['key'], good=good, cue=cue, weak=weak,
                    alarm=res['alarm'], follow=res['follow_up'], box=res['box'], other=res['secondary_box'],
                    primary=res['smoke_probability'], secondary=res['secondary_score'])
        a = perf_counter()
        if rule.agrees(base['box'], base['other']) and good and not (cue or weak or base['alarm'] or base['follow']):
            require(meta['images']['normal']['size'] != meta['images']['primary']['size'],
                    'Repeated scale is not independent support')
            raw = bench._decode(alt)
            big, aux = net.primary(raw), net.secondary(raw)
            base.update(big=big[1], aux=aux[1])
        flags = rule.propose(base, history)
        history.append(base)
        b = perf_counter()
        other, box = third(bench._decode(normal))
        tube.append(dict(file=sample['key']+'/normal.jpg', sha256=digest(normal), timestamp=stamp,
                         prediction=dict(yolo11s=other, candidate_box=box)))
        decision = temporal(list(tube))
        rows.append(dict(**base, **flags, third=other, third_box=box, temporal=decision,
                         ms=[round(v*1000, 3) for v in (a-begin, b-a, perf_counter()-b)]))
    return rows


def replay(root, out, part):
    from generic_agents.fire_compute import load_detector
    net = load_detector('coreml')
    require([net.primary.digest, net.secondary.digest] == [bench.PRIMARY, bench.SECONDARY], 'Wrong models')
    folder = (out/'encoded'/part).resolve()
    third = bench.Candidate(root/'盲测/pyronear11.onnx')
    temporal = seq.temporal_predictor(root/'盲测/temporal-model.bin', folder)
    base = out/'runs'/part
    protocol = seal(base/'method.json', method(part))
    pins = {}
    for i, (warmup, items) in enumerate(batches(folder, part)):
        dest = base/f'{i:03}.json'
        if not dest.exists():
            rows = score(net, third, temporal, folder, warmup+items)[len(warmup):]
            seal(dest, dict(protocol=protocol, rows=rows))
        blob = dest.read_bytes()
        record = json.loads(blob)
        require(record['protocol'] == protocol and [s['key'] for s in record['rows']]
                == [s['key'] for s in items], 'Unmatched checkpoint')
        pins[dest.name] = digest(blob)
        print('verified', i+1, flush=True)
    print(part, seal(base/'index.json', dict(method=protocol, blocks=pins)), flush=True)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('out', type=Path)
    cli.add_argument('part', choices=PINS)
    args = cli.parse_args()
    replay(args.root, args.out, args.part)
