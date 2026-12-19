"""Freeze the two prior watch days and replay the deployed detector pair in order."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json

from scripts.fire_bench import PRIMARY, SECONDARY, checksum
from scripts.fire_codec_pairs import pair, inputs
from scripts.fire_feature_maps import seal, checked
from scripts.fire_fine_data import manifest
from scripts.fire_prior_cues import require

ARCHIVE = 'dafcf60ffc3d106cc252a4a30b27e2b6dc88b0f1dc8ecac0066bcca930a73d2b'


def controls(root, output):
    import av
    from PIL import Image
    from scripts.fire_gateway_keyframes import OPTIONS
    require(av.__version__=='16.1.0')
    folder = root/'连续视频/网关逐帧复核/stills'
    base = json.loads(checked(folder/'sealed.json',ARCHIVE))
    source = json.loads(checked(folder/'plan.json',base['plan']))
    files = sorted((int(name.split('/')[-1][:-4]),name,key) for name,key in source['images']
                   if name.startswith('连续值守对照/'))
    require(len(files)==len(set(k for _,_,k in files))==2880)
    require(all(0<r[0]-l[0]<=90 for l,r in zip(files,files[1:])))
    require(files[0][0]==1796284806 and files[-1][0]==1796457546)
    storage = output/'days'
    def prepare(item):
        stamp,name,key = item
        src = (root/name).resolve()
        require(src.is_relative_to(root.resolve()))
        with Image.open(src) as image:
            size = list(image.size)
        rec = pair(storage,root,dict(file=name,digest=key,size=size))
        return dict(rec,stamp=stamp,group='bh-west',site='bh')
    pins = {}
    with ThreadPoolExecutor(6) as pool:
        for i in range(0,len(files),96):
            file = storage/f'{i:04}.json'
            subset = files[i:i+96]
            if not file.exists():
                rows = list(pool.map(prepare,subset))
                seal(file,dict(rows=rows,archive=ARCHIVE,options=OPTIONS))
            pins[file.name] = checksum(file.read_bytes())
            data = json.loads(checked(file,pins[file.name]))
            require(data['archive']==ARCHIVE and data['options']==OPTIONS)
            require([(r['stamp'],r['digest']) for r in data['rows']] == [(t,k) for t,_,k in subset])
            print('control',i+len(subset),flush=True)
    print(seal(storage/'index.json', pins))


def load(root,output,index,days):
    # Strip labels and offsets before producing either set of predictions.
    rows = manifest(root/'烟羽专用训练/history','timeline')
    data = inputs(output/'data',index,'timeline',rows)
    for record,item in zip(data,rows,strict=True):
        record.update({k:item[k] for k in ('group','site','stamp')})
    folder = output/'days'
    ledger = json.loads(checked(folder/'index.json',days))
    controls = []
    for name,pin in sorted(ledger.items()):
        require('/' not in name and name.endswith('.json'))
        block = json.loads(checked(folder/name,pin))
        require(block['archive']==ARCHIVE)
        controls.extend(block['rows'])
    require(len(data)==1105 and len(controls)==2880)
    require(len({r['digest'] for r in data+controls})==3985)
    return {'timeline':(output/'data/timeline',data), 'days':(folder,controls)}


def baseline(root,output,index,days,provider):
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    from generic_agents.fire_watch_focus import location, review_cue
    from scripts.fire_codec_views import groups
    model = load_detector(provider)
    require([model.primary.digest,model.secondary.digest]==[PRIMARY,SECONDARY])
    results = {}
    for split,(folder,records) in load(root,output,index,days).items():
        rows = [None]*len(records)
        for ids in groups(records):
            model._history.clear()
            for i in ids:
                r = records[i]
                raw = checked(folder/(r['digest']+'.watch.jpg'),r['watch'])
                when = datetime.fromtimestamp(r['stamp'],timezone.utc)
                prediction = model.analyze(raw,captured_at=when,scope_id='archive',
                                           source_id=r['group'],view_id=r['group'], threshold=.5)
                res, = inspect_frames([prediction],[(when,raw)])
                require(res['secondary_score'] is not None)
                good = (res['visibility']=='detail' and not res.get('signal_missing')
                        and not res.get('view_changed')
                        and res.get('observation_issue') not in ('frozen','stale','low_detail'))
                cue = location(res,.5)
                if not cue and good and res['category']=='weak':
                    cue = review_cue(dict(res,threshold=.5))
                rows[i] = dict(digest=r['digest'], watch=r['watch'], good=good, cue=cue,
                    alarm=res['alarm'], follow=res['follow_up'], weak=res['category']=='weak',
                    primary=res['smoke_probability'], secondary=res['secondary_score'])
                if (i+1)%400==0:
                    print(split,i+1,flush=True)
        results[split] = rows
        print(split,len(rows),flush=True)
    print(seal(output/'baseline.json', dict(index=index,days=days,provider=provider,
             models=[PRIMARY,SECONDARY],scores=results)))


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root',type=Path)
    ap.add_argument('output',type=Path)
    ap.add_argument('--index')
    ap.add_argument('--days')
    ap.add_argument('--provider', default='coreml')
    args = ap.parse_args()
    if not args.index and not args.days:
        controls(args.root, args.output)
    else:
        require(args.index and args.days)
        baseline(**vars(args))
