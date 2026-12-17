"""Re-run the reference detector in capture order, never feeding it candidate outputs."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
import os

from scripts.fire_bench import PRIMARY, SECONDARY, THRESHOLD
from scripts.fire_pair_eval import read
from scripts.fire_pair_data import freeze, sha
from generic_agents.fire_compute import load_detector


def baseline(root, records, dest, provider):
    groups=defaultdict(list)
    keys=set()
    for row in records:
        if row['digest'] in keys:
            raise ValueError('Frame repeated')
        keys.add(row['digest'])
        groups[row['group']].append(row)
    engine=load_detector(provider)
    if (engine.primary.digest,engine.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Wrong camera model')
    out=[]
    for group,items in sorted(groups.items()):
        previous=None
        for row in sorted(items,key=lambda x:x['stamp']):
            if previous is not None and row['stamp']<=previous:
                raise ValueError('Check camera clock')
            previous=row['stamp']
            path=(root/row['file']).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError('Archive path')
            data=path.read_bytes()
            if sha(data)!=row['digest']:
                raise ValueError('Image changed')
            prediction=engine.analyze(data,captured_at=datetime.fromtimestamp(row['stamp'],timezone.utc),
                scope_id='independent-replay',source_id=row['site'],view_id=group,threshold=THRESHOLD)
            if prediction['secondary_score'] is None:
                raise ValueError('Missing secondary output')
            out.append(dict(key=row['digest'],stamp=row['stamp'],group=group,
                            score=prediction['smoke_probability'],
                            primary=prediction['box'] if prediction['alarm'] else None,
                            dual=prediction['follow_up_box'] if prediction['follow_up'] else None))
        print('compared',len(out),flush=True)
    freeze(dest,out)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('manifest',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('--provider',choices=('cpu','coreml'),default='cpu')
    args=parser.parse_args()
    baseline(args.root,read(args.manifest),args.dest,args.provider)
