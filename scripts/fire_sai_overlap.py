"""Post-hoc diagnosis only. A vote on a photo does not imply co-location."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from pathlib import Path
import json

from scripts.fire_sai_results import open_predictions, truth_for
from scripts.fire_sai_source import encode, require, sha, store
from scripts.fire_sai_score import _iou, score

ARCHIVE={
    'blind-v1':('442711eb40e7c172d97269a99c75a0929687e9c34da7bfe720109386111c48b4',
                '0ef564a67357fa66be37058ab41ee924951ecd22dc82e28db8a9ac8f0536f9ef'),
    'localize-holdout':('32ad8b10d6597166c12db6d2f1509ec1f9be8a6aeab95e0c30e9ed2e51d12acc',
                        'c209ad0fbd9fd6246b053b54a9626e5c8f7b3097ed65f89b3c3198d3d75c31e9')
}
NAMES=('primary','secondary','candidate')
HISTORIC=('yolo11n','yolov8s','yolo11s')
RED_OVERLAY='b96bd45b5d8652664e3384b8beb35aa2cb24c98d3ab9d5a496e6b5b873baf190'


def compare(rows):
    """Each row contains the triggered and localized method indices for one image."""
    result={}
    for name in (*NAMES,'any','two','two_localized'):
        tally=Counter(dict(trigger=0,location=0))
        for on,matched in rows:
            require(matched<=on,'Invalid hit')
            if name in NAMES:
                active=NAMES.index(name) in on
                located=NAMES.index(name) in matched
            else:
                active=len(on)>=(1 if name=='any' else 2)
                located=active and len(matched)>=(2 if name=='two_localized' else 1)
            tally.update(dict(trigger=int(active),location=int(located)))
        result[name]=dict(tally)
    return dict(images=len(rows),methods=result)


def external(rows,truth):
    score(truth,rows,candidate=True)
    groups=defaultdict(list)
    for row in rows:
        boxes=truth[row['sha']]
        on={idx for idx,m in enumerate(NAMES) if row[m]>=.5}
        matched={idx for idx in on if row[NAMES[idx]+'_box'] and
                 any(_iou(row[NAMES[idx]+'_box'],box)>=.1 for box in boxes)}
        if not boxes:
            groups['empty'].append((on,matched))
            continue
        groups['positive'].append((on,matched))
        if row['sha']!=RED_OVERLAY:
            groups['remove_confirmed_overlay'].append((on,matched))
        longest=max(max(r-l,b-t) for l,t,r,b in boxes)
        band=next(v for v in (.02,.05,.1,1.) if longest<=v)
        groups[f'largest_box_through_{band}'].append((on,matched))
    return {k:compare(v) for k,v in groups.items()}


def historic(folder,name):
    def read(file,pin):
        raw=(folder/name/file).read_bytes()
        require(sha(raw)==pin,'Wrong prior archive')
        return json.loads(raw)
    index,locations=ARCHIVE[name]
    keys=read('results.json',index)['events']
    data=read('locations.json',locations)['details']
    predictions={}
    for event in sorted({item['event'] for item in data}):
        target=keys[event]
        rec=json.loads((folder/name/'events'/(target+'.json')).read_bytes())
        digest=rec.pop('integrity')
        require(digest==sha(json.dumps(rec,sort_keys=True,separators=(',',':'),
                                        ensure_ascii=False,allow_nan=False).encode()) and
                rec['signature']==target and rec['event']==event,'Mismatched archive')
        for r in rec['scores']:
            predictions[event,r['sha256']]=r
    all_rows=[]
    early=[]
    for entry in data:
        row=predictions[entry['event'],entry['sha256']]
        on={idx for idx,m in enumerate(HISTORIC) if row[m]>=.5}
        hits={idx for idx in on if (entry['iou'][HISTORIC[idx]] or 0)>=.1}
        all_rows.append((on,hits))
        if 0<=entry['offset']<=60:
            early.append((on,hits))
    return dict(all_labelled=compare(all_rows),first_minute=compare(early))


if __name__=='__main__':
    cli=ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('pin')
    cli.add_argument('--archive',type=Path)
    args=cli.parse_args()
    batch,rows=open_predictions(args.root,args.pin)
    record=dict(pin=args.pin,post_hoc=external(rows,truth_for(args.root,batch)))
    if args.archive:
        record['historical']={name:historic(args.archive,name) for name in ARCHIVE}
    body=encode(record)
    store(args.root/('overlap-with-history.json' if args.archive else 'overlap.json'),body)
    print(sha(body))
    for name,result in record.get('historical',{}).items():
        for key,x in result.items():
            print(name,key,x['images'],[(m,y['location']) for m,y in x['methods'].items()])
