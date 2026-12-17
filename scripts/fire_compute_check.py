"""Replay a complete locked CPU trial on the local accelerated runtime."""
from argparse import ArgumentParser
from datetime import datetime, timezone
import os
from pathlib import Path

from generic_agents.fire_compute import load_detector
from scripts.fire_bench import PRIMARY, SECONDARY, THRESHOLD, _read, save
from scripts.fire_bench_report import replay_inputs


def differences(before, after):
    if after['secondary_score'] is None:
        raise ValueError('Missing auxiliary inference')
    delta = max(abs(before['yolo11n']-after['smoke_probability']),
                abs(before['yolov8s']-after['secondary_score']))
    # Validate model scores, decisions, and presentation of uncertainty.
    fields = (('primary_or_review','follow_up'), ('category','category'), ('issue','observation_issue'))
    changed = ((before['yolo11n'] >= THRESHOLD) != after['alarm'] or
               any(before[key] != after.get(field) for key, field in fields))
    offset = 0.
    for src, dst in (('box','box'),('second_box','secondary_box'),('review_box','follow_up_box')):
        a,b = before[src],after[dst]
        if a is not None and b is not None:
            offset=max(offset,*(abs(x-y) for x,y in zip(a,b,strict=True)))
        elif a!=b:
            offset=1.
    return delta, offset, changed


def check(manifest, reference, report):
    if report.exists():
        raise FileExistsError('Select an unused output for this trial')
    detector = load_detector('coreml')
    if (detector.primary.digest,detector.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Not the reference model pair')
    result = dict(complete=False,frames=0,events=0,score_delta=0.,box_delta=0.,
                  changed_decisions=0,nonidentical=0,issues=[])
    last=None
    for row in replay_inputs(manifest,reference):
        fid=row['fire_id']
        if fid!=last:
            detector._history.clear()
            result['events']+=1
            last=fid
            save(report,result)
        raw=_read(manifest.resolve().parent,row)
        entry=detector.analyze(raw,captured_at=datetime.fromtimestamp(row['timestamp'],timezone.utc),
            scope_id=fid,source_id=row['site'],view_id=row['group']+'@'+row['view'],threshold=THRESHOLD)
        delta,box,diff=differences(row['prediction'],entry)
        result['frames']+=1
        result['score_delta']=max(delta,result['score_delta'])
        result['box_delta']=max(box,result['box_delta'])
        result['changed_decisions']+=int(diff)
        result['nonidentical']+=int(bool(delta or box))
        if diff or box>1e-4 or delta>1e-4:
            result['issues'].append(dict(sha=row['sha256'],score_delta=delta,box_delta=box,decision=diff))
    if not result['frames']:
        raise ValueError('No frames compared')
    result['complete']=True
    save(report,result)
    return result


if __name__=='__main__':
    os.umask(0o077)
    p=ArgumentParser(description=__doc__)
    for name in ('manifest','reference','report'):
        p.add_argument(name,type=Path)
    summary=check(**vars(p.parse_args()))
    print({k:v for k,v in summary.items() if k!='issues'})
    if summary['issues']:
        raise SystemExit('Differences require review')
