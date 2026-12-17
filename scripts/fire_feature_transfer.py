"""Replay the same frozen model on recent external sequences. No workspace, no notifications."""
import argparse
import io
from datetime import datetime, timezone
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scripts import fire_feature_maps as maps

ARCHIVE='3bfa60058814a51cc2d32420d466857c909c9b1087b822cb7c4f2d7432aa43e9'


def inputs(base):
    """Only relative clock differences are known. Never connect distinct archive groups."""
    docs=json.loads(maps.checked(base/'manifest.json',ARCHIVE))
    keys=set()
    frames=[]
    for group in docs['groups']:
        prev=None
        for item in group['rows']:
            clock=datetime.fromisoformat(item['clock'])
            stamp=int((clock-datetime(1970,1,1)).total_seconds())
            file=item['photo_file']
            key=item['photo_sha256']
            if (prev is not None and stamp<=prev) or key in keys:
                raise ValueError('Clock or archive order changed')
            prev=stamp
            keys.add(key)
            blob=maps.checked(base/file,key)
            img=cv2.imdecode(np.frombuffer(blob,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
            frames.append(dict(group=group['archive_group'],site=group['view'],stamp=stamp,
                               digest=key,file=file,size=list(img.shape[1::-1])))
    return frames


def capture(base,dest,frames):
    from generic_agents.fire_compute import load_detector
    from scripts.fire_bench import PRIMARY, SECONDARY
    pair=load_detector('cpu')
    if (pair.primary.digest,pair.secondary.digest)!=(PRIMARY,SECONDARY):
        raise ValueError('Wrong reference detector')
    graph,channels=maps.export()
    ref=json.loads((dest.parent/'recipe.json').read_bytes())
    if maps.digest(graph)!=ref['graph'] or channels!=ref['channels']:
        raise ValueError('Wrong exported features')
    maps.init(graph,channels)
    plan=maps.seal(dest/'inputs.json',dict(input=ARCHIVE,graph=ref['graph'],frames=frames,
                    models=[PRIMARY,SECONDARY],source=maps.digest(Path(__file__).read_bytes())))
    rows=[]
    for row in frames:
        key=row['digest']
        rec=maps.extract((base,row,dest/'cache',plan))
        # A timezone-aware relative clock is required by the detector. No local UTC claim.
        result=pair.analyze(maps.checked(base/row['file'],key),
            captured_at=datetime.fromtimestamp(row['stamp'],tz=timezone.utc),
            scope_id='archive',source_id=row['group'],view_id=row['site'])
        if result['secondary_score'] is None:
            raise ValueError('Secondary detector unavailable')
        rows.append(dict(record=rec,base=result['follow_up_box'],issue=result['observation_issue'],
                         score=result['smoke_probability'],aux=result['secondary_score']))
    print(maps.seal(dest/'reference.json',dict(plan=plan,rows=rows)))


def predict(base,dest,frames):
    from scripts import fire_feature_contrast as pool, fire_feature_predict as policy
    from scripts.fire_plume_inputs import partition
    raw=(dest/'reference.json').read_bytes()
    reference=json.loads(raw)
    inputs=json.loads(maps.checked(dest/'inputs.json',reference['plan']))
    if inputs['frames']!=frames or inputs['source']!=maps.digest(Path(__file__).read_bytes()):
        raise ValueError('Changed transfer plan')
    table={}
    for row,item in zip(frames,reference['rows'],strict=True):
        rec=item['record']
        if rec['key']!=row['digest'] or rec['recipe']!=reference['plan']:
            raise ValueError('Missing archive output')
        table[row['digest']]=item
    def vectors():
        for seq in partition(frames):
            arrays={}
            for item in pool.describe(seq):
                key=item['key']
                rec=table[key]['record']
                buf=maps.checked(dest/'cache'/(key+'.npy'),rec['sha'])
                arrays[key]=np.load(io.BytesIO(buf),allow_pickle=False).astype(np.float32)
                if item['refs']:
                    data,coords=pool.select(arrays[key],[arrays[k] for k in item['refs']],rec['geo'])
                    yield key,data,coords
    predictions=policy.score_all(vectors(),policy.ensemble(dest.parent))
    rows=policy.package(frames,predictions)
    for row in rows:
        row['base']=table[row['key']]['base']
    ledger=maps.seal(dest/'predictions.json',dict(input=ARCHIVE,source=maps.digest(raw),rows=rows,
         weights=policy.WEIGHTS,limits=policy.LIMITS))
    print('predictions',ledger)


def evaluate(base,dest):
    from scripts.fire_feature_audit import at
    from scripts.fire_onset_rank import iou
    result=json.loads((dest/'predictions.json').read_bytes())
    entries={s['key']:s for s in result['rows']}
    if result['input']!=ARCHIVE or len(entries)!=len(result['rows']):
        raise ValueError('Unmatched transfer IDs')
    summaries=[]
    for sample in json.loads(maps.checked(base/'manifest.json',ARCHIVE))['groups']:
        times=[]
        for x in sample['rows']:
            maps.checked(base/x['label_file'],x['label_sha256'])
            y=entries.pop(x['photo_sha256'])
            def match(box):
                if box is None:
                    return None
                return max((iou(box,label) for label in x['boxes_xyxy']),default=0.)
            times.append(dict(seconds=x['relative_seconds'],marked=bool(x['boxes_xyxy']),
                ready=bool(y['refs']),prior=match(y['base']),temporal=match(y['base'] or at(y,'temporal')),
                appearance=match(y['base'] or at(y,'appearance'))))
        summaries.append(dict(group=sample['archive_group'],times=times))
    if entries:
        raise ValueError('Unexpected external frames')
    print('scored',maps.seal(dest/'summary.json',dict(groups=summaries,
        predictions=maps.digest((dest/'predictions.json').read_bytes()))))


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('phase',choices=['capture','predict','evaluate'])
    args=parser.parse_args()
    source=args.root/'新时序盲样'
    folder=args.folder/'external'
    if args.phase=='evaluate':
        evaluate(source,folder)
    else:
        (capture if args.phase=='capture' else predict)(source,folder,inputs(source))
