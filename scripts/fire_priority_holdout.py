"""Use original, single-image smoke alerts on a separate set of stills. No answers required."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import json
import os
from scripts.fire_pair_data import freeze,sha
from scripts.fire_bench import PRIMARY,SECONDARY,THRESHOLD
from generic_agents.fire_compute import load_detector


def replay(root,manifest,destination,provider):
    inputs=manifest.read_bytes()
    records=json.loads(inputs)
    if (not records or len({r['sha256'] for r in records})!=len(records)
            or any(k in r for r in records for k in ('boxes','bbox','truth','label'))):
        raise ValueError('Blind inputs only')
    engine=load_detector(provider)
    if (engine.primary.digest,engine.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Wrong camera weights')
    results=[]
    for record in records:
        path=(root/record['file']).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError('Out-of-bounds archival file')
        data=path.read_bytes()
        if sha(data)!=record['sha256']:
            raise ValueError('Unverified observation')
        outcome=engine.analyze(data,captured_at=datetime.fromtimestamp(record['timestamp'],timezone.utc),
            scope_id='independent-replay',source_id=record['site'],view_id='',threshold=THRESHOLD)
        if outcome['secondary_score'] is None:
            raise ValueError('Missing secondary detector')
        results.append(dict(digest=record['sha256'],raw=outcome['smoke_probability'],
              trigger=outcome['follow_up'],box=outcome['follow_up_box']))
    doc=dict(source=sha(inputs),models=[PRIMARY,SECONDARY],results=results)
    freeze(destination,doc)
    print('processed',len(records))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('root','manifest','destination'):
        p.add_argument(key,type=Path)
    p.add_argument('--provider',choices=['cpu','coreml'],default='cpu')
    replay(**vars(p.parse_args()))
