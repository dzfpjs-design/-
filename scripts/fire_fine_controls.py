"""Measure single observations on publisher-flagged nuisance reports; do not fabricate history."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from scripts.fire_pair_data import sha,freeze
from scripts.fire_pair_background import checked
from scripts.fire_bench import PRIMARY,SECONDARY,THRESHOLD
from generic_agents.fire_compute import load_detector

FRENCH_CONTROLS = '1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c'


def run(root, output, provider):
    records = json.loads(checked(root/'manifest.json',FRENCH_CONTROLS))
    engine = load_detector(provider)
    if (engine.primary.digest,engine.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Unknown models')
    if any(r['truth']!=0 for r in records) or len({r['sha256'] for r in records})!=len(records):
        raise ValueError('Need distinct labeled controls')
    results=[]
    for row in records:
        path = (root/row['file']).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError('Control path')
        data = path.read_bytes()
        if sha(data)!=row['sha256']:
            raise ValueError('Control changed')
        p = engine.analyze(data,captured_at=datetime.fromtimestamp(row['timestamp'],timezone.utc),
               scope_id='independent-replay',source_id=row['site'],view_id='',threshold=THRESHOLD)
        if p['secondary_score'] is None:
            raise ValueError('Secondary detector unavailable')
        results.append(dict(key=row['sha256'],primary=p['smoke_probability'],
            secondary=p['secondary_score'],alarm=p['alarm'],follow=p['follow_up'],
            first=p['box'],second=p['secondary_box'],review=p['follow_up_box']))
    freeze(output/'controls.json',results)
    print('completed controls',len(results))


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('output',type=Path)
    p.add_argument('--provider',choices=['cpu','coreml'],default='cpu')
    run(**vars(p.parse_args()))
