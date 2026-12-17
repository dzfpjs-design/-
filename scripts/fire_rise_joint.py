"""Freeze a conservative two-network confirmation rule on the same image timeline."""
import argparse
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_bounds_eval as bounds, fire_focus_scan as scan, fire_focus_crops as crops
from scripts import fire_rise_predict as predictor, fire_rise_score as measure
from scripts.fire_onset import lock, read, require
from scripts.fire_onset_rank import iou
from scripts.fire_focus_scan import pin, data
from scripts.fire_plume_results import assess


def agree(high, refined):
    """Only add a hint if both methods localized the same small region."""
    if not high or not refined:
        return None
    for l, t, r, b in (high, refined):
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1 and (r-l)*(b-t) < .15):
            return None
    return refined if iou(high, refined) >= .25 else None


def methods(row, branch, existing):
    require(all(row[k] == branch[k] for k in ('stamp', 'group', 'key')), 'Different frames')
    return dict(refined=existing or branch['plain'], guarded=existing or branch['guarded'],
                joint=existing or agree(row['rise'], branch['guarded']))


@torch.inference_mode()
def forecast(root, dest, device, source_sha):
    cv2.setNumThreads(1)
    src, records = predictor.frames(root, 'unseen', source_sha)
    seen = {r['digest'] for k in ('train', 'valid') for r in scan.source(root, k)[1]}
    require(not seen.intersection(r['digest'] for r in records), 'Repeated image')
    folder = dest/'unseen'/'edge'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    head, rule = bounds.load(root/'烟羽边界精修', device)
    dense = root/'微弱烟羽定位/dense'
    spec = scan.frozen(dense)
    net = scan.model.Head().to(device)
    net.load_state_dict(torch.load(dense/spec['weights'], map_location='cpu', weights_only=True))
    net.eval()
    plan = dict(inputs=source_sha, device=device, rule=rule, dense=spec['sha'], code={
        Path(f).name: data.file_sha(Path(f)) for f in
        (__file__, scan.__file__, crops.__file__, bounds.__file__, measure.__file__)})
    lock(folder/'plan.json', plan)
    by_key = {}
    for seq in data.partition(records):
        result = folder/(scan.key(seq)+'.json')
        if result.exists():
            values = predictor.read_packet(result, pin(plan))
        else:
            rows, images = scan.frames(src, seq)
            valid = [r for r in rows if r['state'] == 'ok']
            for start in range(0, len(images), 6):
                batch = scan.model.prepare(np.stack(images[start:start+6]), device)
                for item, proposals in zip(valid[start:start+6], scan.peaks(net(batch)), strict=True):
                    item['peaks'] = proposals
            paths = crops.extract(src, seq, rows, folder)
            batch = [np.load(folder/p['file'], allow_pickle=False) for p in paths]
            results = iter(bounds.outputs(head, np.concatenate(batch), device) if batch else [])
            values = [bounds.prediction(row, results, rule) for row in rows]
            require(next(results, None) is None, 'Unassigned prediction')
            predictor.seal(result, pin(plan), values)
        require([v['key'] for v in values] == [r['digest'] for r in seq], 'Unordered result')
        by_key.update({v['key']: v for v in values})
        print('bounded', len(by_key), len(records), flush=True)
    predictor.seal(folder/'all.json', pin(plan), [by_key[r['digest']] for r in records])


def read_bounds(root, dest, part):
    if part == 'unseen':
        sub = dest/part/'edge'
        plan = read(sub/'plan.json')
        require(plan['rule'] == read(root/'烟羽边界精修/decision-rule.json')
                and plan['inputs'] == read(dest/part/'plan.json')['input_sha']
                and plan['code'][Path(__file__).name] == data.file_sha(Path(__file__)), 'Plan mismatch')
        return predictor.read_packet(sub/'all.json', pin(plan))
    base = root/'烟羽边界精修'
    packet = read(base/part/'bounds.json')
    require(packet['sha'] == pin(packet['records']) and
            packet['signature'] == pin(dict(rule=read(base/'decision-rule.json'),
                                            inputs=read(base/part/'ready.json'))), 'Changed bounds')
    return packet['records']


def judge(root, dest, part, lock_sha):
    boundary = read_bounds(root, dest, part)
    original, report = measure.summarize(root, dest, part, lock_sha if part == 'unseen' else None)
    for row, item in zip(original, boundary, strict=True):
        row.update(methods(row, item, row['original'] if part in ('watch','clear','unseen') else row['dual']))
        row['boundary'] = item['guarded']
    if part in ('watch','clear'):
        summary = {k: dict(frames=sum(bool(r[k]) for r in original), spans=len(measure.focus.spans(original, k)))
                   for k in ('original', 'refined', 'guarded', 'combined', 'joint')}
    elif part == 'unseen':
        base = root/'独立首烟'
        groups = read(base/'truth/groups.json', read(base/'lock.json',lock_sha)['files']['truth/groups.json'])
        summary = {}
        for kind in ('all', 'strict', 'daytime', 'unseen_view', 'strict_daytime'):
            keys = {g['group'] for g in groups if {'all': True, 'strict': g['strict'], 'daytime': g['daytime'],
                    'unseen_view': not g['view_seen_training'],
                    'strict_daytime': g['strict'] and g['daytime']}[kind]}
            rows = [r for r in original if r['group'] in keys]
            summary[kind] = {k: measure.timed(rows, k) for k in (*measure.SIGNALS, 'refined','guarded','joint')}
    else:
        summary = {k: assess(original, k) for k in ('dual', 'extended', 'refined', 'guarded', 'joint')}
    lock(dest/part/'agreement.json', dict(summary=summary, code=data.file_sha(Path(__file__)),
                                         observations=pin(original)))
    return original, summary


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('dest', type=Path)
    p.add_argument('--predict-sha')
    p.add_argument('--lock-sha')
    p.add_argument('--device', default='mps', choices=['cpu','mps'])
    args = p.parse_args()
    if args.predict_sha:
        forecast(args.root, args.dest, args.device, args.predict_sha)
    else:
        for k in predictor.PARTS:
            _, result = judge(args.root, args.dest, k, args.lock_sha)
            print(k, list(result))
