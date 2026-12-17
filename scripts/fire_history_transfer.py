"""An independent transfer trial. Input preparation intentionally has no labels."""
import argparse
from pathlib import Path
import os

from scripts.fire_pair_background import checked
from scripts.fire_pair_data import freeze
from scripts.fire_pair_eval import read
from scripts.fire_history_views import digest

FRENCH_INPUTS='e3892ae81eac56873a5205926358dee40e081384ca868fa3e9c24f4f20150761'


def samples(source,folder):
    import json
    chosen=json.loads(checked(source/'inputs.json',FRENCH_INPUTS))
    if len({r['source_date'] for r in chosen})!=64 or len(chosen)!=64:
        raise ValueError('Changed test scope')
    occupied=set()
    for split in ('train','valid','timeline'):
        for row in read(folder/'history'/(split+'.json')):
            occupied.add(row['digest'])
    output=[]
    for case in chosen:
        current=case['timestamp']
        times=[]
        for i,row in enumerate([case,*case['history']]):
            path=(source/row['file']).resolve()
            if (not path.is_relative_to(source.resolve()) or digest(path)!=row['sha256'] or
                    row['sha256'] in occupied or current-row['timestamp']!=row.get('dt',0)):
                raise ValueError('Duplicate, stale, or changed sample')
            times.append(row['timestamp'])
            occupied.add(row['sha256'])
            output.append(dict(stamp=row['timestamp'],group=case['group'],site=case['site'],
                               target=i==0,file=row['file'],digest=row['sha256'],
                               size=[row['width'],row['height']]))
        if len(times)!=4 or times!=sorted(set(times),reverse=True):
            raise ValueError('Missing reference')
    return sorted(output,key=lambda r:(r['group'],r['stamp']))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('folder',type=Path)
    p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu')
    args=p.parse_args()
    records=samples(args.source,args.folder)
    freeze(args.folder/'history/external.inputs.json',records)
    from scripts.fire_history_features import process
    process(args.source,args.folder,'external',args.device,records)
