"""Replay candidates in chronological order. Only the scorer may see labels."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics
import time

from scripts import fire_bench as bench
from scripts.fire_candidates import predict
from scripts.fire_candidates_extract import read
from scripts.fire_localization import normalize, overlap

SPLITS = {'development':20, 'holdout':42, 'holdout_negative':4}
ANNOTATIONS = ['bboxes.json','anshumand-mislabeled_fires.txt','anshumand-omit_mislabeled.txt']


def protocol(root):
    paths = [Path(__file__).with_name(name+'.py') for name in (
        'fire_candidates_extract','fire_candidates','fire_candidates_report','fire_localization')]
    paths += [root/(name+'.json') for name in SPLITS]
    paths += [root/'labels'/name for name in ANNOTATIONS]
    return dict(bench=bench._pin(), hashes={p.name:bench.checksum(p.read_bytes()) for p in paths},
                design='retrospective, excluding published errata, not a new blind trial')


def evaluate(predictions, truth):
    def select(test):
        return [row for row in predictions if test(row)]
    pos = select(lambda r:r['truth']==1)
    neg = select(lambda r:r['truth']==0)
    labelled = [r for r in pos if r['file'] in truth]
    def count(rows):
        return len(set(r['fire_id'] for r in rows))
    def early(rows):
        return count([r for r in rows if 0 <= r['t'] <= 60])
    def counts(rows):
        return dict(events=count(rows),frames=len(rows),early=early(rows))
    def by_method(name):
        boxes = lambda r:r['methods'][name]
        hits = [r for r in pos if boxes(r)]
        false = [r for r in neg if boxes(r)]
        located, loose, first = [], [], []
        for row in labelled:
            target = normalize(truth[row['file']], *row['size'])
            ious = [overlap(b,target) for b in boxes(row)]
            if ious and max(ious)>=.3:
                loose.append(row)
            if ious and max(ious)>=.5:
                located.append(row)
                if ious[0]>=.5:
                    first.append(row)
        return dict(fired=counts(hits), negative=counts(false),
            labelled_response=counts([r for r in labelled if boxes(r)]),
            loose=counts(loose),located=counts(located),top1=counts(first),
            candidates=sum(len(boxes(r)) for r in predictions),
            located_events=sorted(set(r['fire_id'] for r in located)))
    return dict(positive=counts(pos),negative=counts(neg),labelled=counts(labelled),
                methods={name:by_method(name) for name in predictions[0]['methods']})


def run(root, target, split):
    import cv2
    cv2.setNumThreads(1)
    if split not in SPLITS:
        raise ValueError('Unknown split')
    lock = json.loads((target/'lock.json').read_bytes())
    if lock != protocol(root):
        raise ValueError('Inputs or scoring changed after lock')
    labels = root/'labels'
    truth = json.loads((labels/ANNOTATIONS[0]).read_bytes())
    groups, omitted = [set((labels/f).read_text().splitlines()) for f in ANNOTATIONS[1:]]
    folder = target/split
    meta = json.loads((folder/'extraction.json').read_bytes())
    source = root/(split+'.json')
    data = json.loads(source.read_bytes())
    if (meta['manifest']!=bench.checksum(source.read_bytes()) or meta['samples']!=len(data)
            or meta['weights']!=[bench.PRIMARY,bench.SECONDARY]
            or meta['sources']!=lock['bench']['sources']
            or meta['extraction']!=lock['hashes']['fire_candidates_extract.py']
            or len(set(r['fire_id'] for r in data))!=SPLITS[split]):
        raise ValueError('Extraction drift')
    history = defaultdict(list)
    predictions = []
    for row in sorted(data,key=lambda r:r['timestamp']):
        if row['group'] in groups or row['group']+'/'+Path(row['file']).stem in omitted:
            continue
        cache = read(folder/(row['sha256']+'.json'))
        raw = bench._read(root.resolve(), row)
        start = time.perf_counter()
        methods = predict(raw,cache,row['timestamp'],row['fire_id'],row['site'],row['view'],
                          history[row['fire_id'],row['group'],row['view']])
        predictions.append(dict(**{k:row[k] for k in ('fire_id','file','t','truth','sha256')},
            methods=methods, size=cache['size'],extra_ms=(time.perf_counter()-start)*1000,
            full_ms=cache['full_ms'],cost_ms=cache['cost_ms']))
    report = evaluate(predictions,truth)
    report['omitted_frames'] = len(data)-len(predictions)
    report['mean_ms'] = {k:statistics.mean(r[k] for r in predictions)
                         for k in ('full_ms','cost_ms','extra_ms')}
    bench.save(target/(split+'.predictions.json'),predictions)
    bench.save(target/(split+'.results.json'),report)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('target',type=Path)
    parser.add_argument('step',choices=['lock',*SPLITS])
    args=parser.parse_args()
    if args.step=='lock':
        args.target.mkdir(exist_ok=True,parents=True)
        with (args.target/'lock.json').open('xb') as stream:
            stream.write(bench.encode(protocol(args.root)))
    else:
        run(args.root,args.target,args.step)
