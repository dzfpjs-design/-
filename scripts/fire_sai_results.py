"""Join a sealed, label-free replay with verified upstream YOLO labels."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from math import ceil
from pathlib import Path
import re

from scripts.fire_sai_score import score
from scripts.fire_sai_source import INDEX, REV, encode, load, require, sha, store, verify


def annotations(raw):
    if not raw:
        return []
    lines=raw.decode('utf-8').splitlines()
    require(lines,'Missing annotations')
    labels=[]
    for line in lines:
        cells=line.split()
        require(len(cells)==5 and cells[0]=='0','Unexpected YOLO class or format')
        cx,cy,w,h=map(float,cells[1:])
        require(0<=cx<=1 and 0<=cy<=1 and 0<w<=1 and 0<h<=1,'Invalid coordinates')
        corners=[cx-w/2,cy-h/2,cx+w/2,cy+h/2]
        require(all(-.00001<=c<=1.00001 for c in corners),'Out-of-frame label')
        labels.append([min(1.,max(0.,c)) for c in corners])
    return labels


def open_predictions(root,pin):
    batch=load(root)
    raw=(root/'predictions.json').read_bytes()
    require(sha(raw)==pin,'Wrong prediction fingerprint')
    packet=json.loads(raw)
    policy=(root/'protocol.json').read_bytes()
    require(sha(policy)==packet['protocol'],'Protocol mismatch')
    config=json.loads(policy)
    require(config['revision']==REV and config['files']==INDEX and config['threshold']==.5
            and config['n']==len(batch) and config['iou']==[.1,.5] and config['top_boxes']==1
            and config['unit']=='single_image','Different input or operating point')
    rows=packet['rows']
    require([x['sha'] for x in batch]==[r['sha'] for r in rows],'Incomplete or reordered predictions')
    for entry,row in zip(batch,rows,strict=True):
        require(re.fullmatch('[0-9a-f]{64}',row['pixels']) and len(row['us'])==2 and
                all(type(v) is int and v>0 for v in row['us']),'Missing pixel or timing record')
        require(verify((root/'images'/(entry['sha']+'.jpg')).read_bytes(),entry['n'],entry['sha']),
                'Original mismatch')
    return batch,rows


def truth_for(root,batch):
    truth={}
    for x in batch:
        raw=(root/'labels'/(x['sha']+'.txt')).read_bytes()
        require(verify(raw,x['size'],x['oid']),'Missing or corrupted label')
        require(x['sha'] not in truth,'Duplicate file')
        truth[x['sha']]=annotations(raw)
    return truth


def breakdown(rows,truth):
    result=score(truth,rows,candidate=True)
    repeats=Counter(r['pixels'] for r in rows)
    unique=[r for r in rows if repeats[r['pixels']]==1]
    result['pixel_duplicate_files']=len(rows)-len(unique)
    if 0<len(unique)<len(rows):
        result['unique_pixels_only']=score({r['sha']:truth[r['sha']] for r in unique},unique,candidate=True)
    result['boxes']=sum(map(len,truth.values()))
    result['elapsed_ms']={}
    for i,name in enumerate(('pair_and_visibility','candidate')):
        times=sorted(r['us'][i] for r in rows)
        result['elapsed_ms'][name]={f'p{p}':round(times[ceil(len(times)*p/100)-1]/1000,2) for p in (50,95)}
    return result


def report(root,pin):
    batch,rows=open_predictions(root,pin)
    truth=truth_for(root,batch)
    result=breakdown(rows,truth)
    body=encode(dict(predictions=pin,truth=sha(encode(truth)),result=result))
    store(root/'results.json',body)
    print('scored',sha(body))
    print('images',result['images'],'positive',result['positive'],'empty',result['empty'],
          'boxes',result['boxes'],'repeated pixels',result['pixel_duplicate_files'])
    for method,value in result['methods'].items():
        print(method,*[value[k] for k in ('positive_triggered','iou_10','iou_50','empty_triggered')])


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('prediction_sha256')
    args=cli.parse_args()
    report(args.root,args.prediction_sha256)
