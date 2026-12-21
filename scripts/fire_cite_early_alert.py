"""Locate the exact first early prompt on the already opened, common-history fire groups."""
from collections import Counter
import json
import os
from pathlib import Path
import sys

from scripts import fire_cite_disputes as trial
from scripts.fire_cite_archive import check
from scripts.fire_cite_origin_check import EVIDENCE
from scripts.fire_occurrence_source import digest, publish, verified_json


def select(report, evidence, tables):
    # Freeze each early prompt. Stop for ties rather than choose a better picture.
    cases, extra = [], {}
    for event, methods in report['events'].items():
        for method, group in methods.items():
            if not group['common_premature']:
                continue
            first = group['first']
            opened = [k for k, v in report['views'].items() if v['identity'] == event
                      and v['methods'][method]['first'] == first]
            check(group['common'] and len(opened)==1, 'Tied or incomplete first prompt requires review')
            key, = opened
            view = report['views'][key]
            row, images, values, _ = tables[key]
            i = [x['epoch'] for x in row['frames']].index(first)
            # Replay has a relative clock. The source archive has the original UTC epoch.
            check(view['first_epoch'] <= first < view['R']
                  and values[i]['epoch'] == first - row['frames'][0]['epoch']
                  and images[i]['sha256'] == values[i]['sha256']
                  and trial.baseline.cite.decisions(values[i], .5)[method] is True, 'Not a first alert')
            frame = images[i]
            sample = dict(at=first, sha=frame['sha256'], file=frame['file'])
            index = {x['at']: x for x in evidence['records'][key]['observations'].values()}
            if first not in index:
                p = Path(row['frames'][i]['frame']).with_suffix('.txt')
                check(not p.is_absolute() and '..' not in p.parts and p.parts[0] in ('train','val'),
                      'Unknown frame')
                name = 'pyronear2025/data/'+str(p.parent/'labels'/p.name)
                target = dict(key=key, side=str(first), at=first, image=sample['sha'])
                check(extra.setdefault(name,target)==target, 'Conflicting image reference')
            else:
                check(all(index[first][k] == v for k,v in sample.items()), 'Inconsistent endpoint')
            cases.append(dict(event=event, key=key, method=method, index=i, image=sample,
                              gap=first-view['L'], nearby=first in index))
    check(len(cases)==29, 'Different first-alert cohort')
    return cases,extra


def inputs(root, out):
    raw,report,tables,_,_ = trial.load(root)
    evidence = verified_json(out/'evidence.json', EVIDENCE)
    cases,extra = select(report,evidence,tables)
    publish(out/'early-plan.json',dict(source=EVIDENCE,first=trial.RESULT, cases=cases,
                                        extra=extra, **trial.baseline.OFFLINE))
    return raw,tables,evidence,cases,extra


def acquire(root, out):
    from scripts.fire_shift_locations import acquire as fetch
    raw,_,_,_,extra = inputs(root,out)
    print('extra',len(extra),flush=True)
    fetch(raw,out/'首报标注',extra)


LABELS = 'f87778beb79ed3fed8bf8d26c69330f007e636850fbb03ea31cd31ecd99539a0'


def localize(box, regions):
    check(box and len(box)==4 and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1,
          'Missing or invalid detection')
    scores = [trial.baseline.iou(box, ref) for ref in regions]
    matches = [i for i, score in enumerate(scores) if score>=.5]
    state = ('no_reference' if not scores else 'ambiguous' if len(matches)>1
             else 'aligned' if matches else 'low_overlap')
    return dict(status=state, scores=scores)


def run(root,out):
    import cv2
    from scripts import fire_bench as bench
    from scripts.fire_tube_boxes import read
    cv2.setNumThreads(1)
    raw,tables,evidence,cases,extra = inputs(root,out)
    labels = trial.adjacent(out/'首报标注',extra,LABELS)
    cfg = json.loads((Path.home()/'.config/generic-agents/smoke-runtime.json').read_bytes())
    secondary = bench._Detector(cfg['GA_SMOKE_SECONDARY_ONNX'], 1024, bench.SECONDARY)
    check(bench.THRESHOLD == .5, 'Changed threshold')
    result, summary = [], {}
    for case in cases:
        key, method, frame = case['key'], case['method'], case['image']
        jpeg = read(raw,frame)
        vote = tables[key][2][case['index']]
        if method=='yolov8s':
            score,box = secondary(bench._decode(jpeg))
            check(score == vote['temporal']['secondary'], 'Different second detector')
        else:
            box = vote[method]['box']
        observations = evidence['records'][key]['observations']
        if case['nearby']:
            refs, = [x['boxes'] for x in observations.values() if x['at']==frame['at']]
        else:
            refs = labels[key,str(frame['at'])]
        match = localize(box,refs)
        result.append(dict(**case, **match, box=box, references=refs))
        summary.setdefault(method,Counter())[match['status']]+=1
    publish(out/'early.json',dict(plan=digest((out/'early-plan.json').read_bytes()), labels=LABELS,
                                    summary=summary, records=result, **trial.baseline.OFFLINE))
    print('verified',digest((out/'early.json').read_bytes()))
    print(json.dumps(summary,sort_keys=True))


if __name__=='__main__':
    os.umask(0o077)
    check(sys.argv[3:] in ([],['--labels']),'Unexpected arguments')
    (acquire if sys.argv[3:] else run)(Path(sys.argv[1]),Path(sys.argv[2]))
