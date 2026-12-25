"""Recover the second detector's actual region on open development photos and gateway frames."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from io import BytesIO
import os
from pathlib import Path

from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_semantic_inputs import DAYS, digest, load, require, store
from scripts import fire_semantic_local as local, fire_semantic_transfer as transfer
from scripts import fire_semantic_probe as probe
from scripts.fire_alert_video import checked

TRANSFER = '00a996ab2b4153bfa3209007649bf632dee5f0b614305d6bba588282606c83b6'
RULES = dict(primary_below=.2,secondary_min=.5,cutoff=0.,exclude_broad=.15,
             variants=['all','local','local_narrow'],keep_existing=True,
             training=False,field_evidence=False,model_release=False,acceptance=False)


def qualifies(row):
    p,q = row['primary'],row['secondary']
    require(_unit(p) and _unit(q),'Invalid score')
    return p<RULES['primary_below'] and q>=RULES['secondary_min']


def capture(job):
    from scripts import fire_shift_packets as packets
    root,work,item,p,q = job
    frame = packets.smoke_detector._decode(local.read(root,work,item))
    a,_ = packets.detector.primary(frame)
    b,box = packets.detector.secondary(frame)
    require((a,b)==(p,q),'Archived detector or input mismatch')
    return dict(item,crop=box)


def encoded_photo(root,work,out,item,ref):
    from PIL import Image
    require(item['sha']==ref['key'],'Wrong day photo')
    with Image.open(BytesIO(local.read(root,work,item))) as source:
        rgb = source.convert('RGB')
        rgb.thumbnail((1280,720))
        buf = BytesIO()
        rgb.save(buf,format='JPEG',quality=72,optimize=False)
    raw = buf.getvalue()
    require(digest(raw)==ref['jpeg'],'Gateway compression changed')
    file = 'frames/'+ref['jpeg']+'.jpg'
    if not (out/file).exists():
        with (out/file).open('xb') as f:
            f.write(raw)
    checked(out/file,ref['jpeg'])
    return dict(file='@/'+file,sha=ref['jpeg'],crop=ref['secondary_box'])


def photos(root,work,out,base,workers):
    from scripts.fire_shift_packets import init
    from scripts.fire_skyline_replay import STILLS
    from scripts.fire_bench import PRIMARY,SECONDARY
    cases,requests,_ = transfer.sets(root,work)
    days = base/'stills'
    ledger = load(days/'sealed.json',DAYS)
    plan = load(days/'plan.json',ledger['plan'])
    require(plan['models']==[PRIMARY,SECONDARY],'Wrong control detectors')
    still = root/'烟羽背景对照/法国单帧'
    french = load(still/'index.json',STILLS)
    lookup = {}
    for packet,pin in ledger['parts'].items():
        require(Path(packet).name==packet,'Invalid day block')
        block = load(days/packet,pin)
        require(block['plan']==ledger['plan'],'Different day plan')
        for r in block['rows']:
            if qualifies(r):
                lookup[r['key']] = r
    for i,pin in enumerate(french['blocks']):
        block = load(still/f'{i:04d}.json',pin)
        require(block['plan']==french['plan'],'Changed control inference')
        for r in block['rows']:
            lookup[r['key']] = dict(primary=r['primary'][0],secondary=r['secondary'][0],
                                    secondary_box=r['secondary'][1])
    frames,jobs,inventory = {},{},{}
    for name,rows in sorted(cases.items()):
        if name.startswith(('joins/','mask/')):
            continue
        inventory[name] = len(rows)
        for i,r in enumerate(rows):
            if not qualifies(r):
                continue
            key = f'{name}/{i}'
            item = requests[r['id']]
            require(item['crop'] is None and not item['file'].startswith('@/'),'Unexpected primary region')
            if name.startswith('camera/'):
                jobs[key] = root,work,item,r['primary'],r['secondary']
            else:
                ref = lookup[item['sha']]
                require(all(ref[k]==r[k] for k in ('primary','secondary')),'Control score drift')
                if name.startswith('days/'):
                    frames[key] = encoded_photo(root,work,out,item,ref)
                else:
                    require(name=='hard/clear','Unexpected controls')
                    frames[key] = dict(item,crop=ref['secondary_box'])
    with ProcessPoolExecutor(max_workers=workers,initializer=init) as pool:
        for i,(key,item) in enumerate(zip(jobs,pool.map(capture,jobs.values(),chunksize=4),strict=True)):
            frames[key] = item
            if i%100==0:
                print('paired',i+1,len(jobs),flush=True)
    return frames,inventory


def videos(root):
    from scripts.fire_bench import PRIMARY,SECONDARY
    from scripts.fire_interval_replay import LOCKS
    from scripts.fire_repeat_evidence import END
    from scripts.fire_wire_probe import source
    base = root/'连续视频/网关逐帧复核'
    ledgers = {}
    for filename,pin in LOCKS.items():
        block = load(base/filename,pin)
        require(ledgers.keys().isdisjoint(block),'Duplicate video results')
        ledgers.update(block)
    expected = {f'{side}{i:02d}/{kind}' for side,n in [('pos',13),('neg',9)]
                for i in range(1,n+1) for kind in ('source','relay')}
    require(ledgers.keys()==expected,'Incomplete video cohort')
    for label,pin in sorted(ledgers.items()):
        name,kind = label.split('/')
        video,_,pts = source(base.parent/'FIRESENSE',name)
        packet = load(base/label/'result.json',pin)
        plan = load(base/label/'plan.json',packet['plan'])
        rows = packet['rows']
        require((plan['primary'],plan['secondary'],plan['threshold'])==(PRIMARY,SECONDARY,.5)
                and video['sha256']==packet['key'] and [r['pts'] for r in rows]==pts
                and pts==sorted(set(pts)) and all(r['frame']==i for i,r in enumerate(rows)),
                'Video timing or detector changed')
        yield label,rows[:END.get(name)],Fraction(video['time_base'])


def run(root,work,out,workers):
    require(1<=workers<=6 and out!=root and out.is_relative_to(root)
            and not out.is_relative_to(work) and not work.is_relative_to(out),'Use separate private outputs')
    (out/'frames').mkdir(parents=True,exist_ok=True,mode=0o700)
    base = root/'连续视频/网关逐帧复核'
    frames,inventory = photos(root,work,out,base,workers)
    for label,rows,_ in videos(root):
        name = 'video/'+label
        inventory[name] = len(rows)
        for r in rows:
            if qualifies(r):
                file = base/label/f"{r['frame']:06d}.jpg"
                frames[f"{name}/{r['frame']}"] = dict(file=str(file.relative_to(root)),sha=r['jpeg'],
                                                        crop=r['secondary_box'])
    missing = [k for k,v in frames.items() if v['crop'] is None]
    require(all(v['crop'] is None or _box(v['crop']) for v in frames.values()),'Invalid secondary region')
    manifest = dict(code=digest(Path(__file__).read_bytes()),model=TRANSFER,policy=RULES,
                    input=probe.INPUT,labels=probe.LABEL,frames=frames,inventory=inventory,missing=missing)
    print('paired',len(frames),'missing',len(missing),'sealed',store(out/'exposures.json',manifest))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    for name in ('root','work','out'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args = parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.out.resolve(),args.workers)
