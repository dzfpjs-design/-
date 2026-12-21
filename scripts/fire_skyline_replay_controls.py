"""Independent, single-frame, same-contrast-head controls. Requires no new detector execution."""
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sys

from scripts import fire_skyline_replay as sky, fire_skyline_replay_score as scoring
from scripts.fire_stream_gaps import PINS, load, require, save

INDEX = 'cb89a4dae48eb3af34d0a3281b4b6eaeb071e3b14001d2c899dacb47b99596e4'
MODEL = 'ae17d4a96ffac366b5f09b23756a2dddb0e91d828412fe0975dac6e96af0b1de'


def proposals(root):
    still = root/'烟羽背景对照/法国单帧'
    index = load(still/'index.json',sky.STILLS)
    for i,pin in enumerate(index['blocks']):
        part = load(still/f'{i:04d}.json',pin)
        require(part['plan']==index['plan'])
        yield from part['rows']


def local(path,index,k):
    record = load(path/(k+'.json'),index['ids'][k])
    require(record['key']==k and record['plan']==index['plan'])
    return record['outputs']


def joint(item, k, pair, heads):
    from generic_agents import smoke_detector as detector
    from generic_agents.smoke_sequence import SmokeFrame
    from scripts import fire_stream_policy as policy
    raw = sky.read(item['file'],k)
    p,b = pair['primary']
    s,c = pair['secondary']
    frame = SmokeFrame('archive','frame','frame',k,datetime(2000,1,1,tzinfo=timezone.utc),p,b,s,c)
    decision = detector._observation(detector._judge(frame,(),.5),detector._decode(raw))
    require(not decision['alarm'] and not decision['follow_up'])
    weak = policy.weak_boxes(p,b,s,c)
    require(weak and list(weak[0])==item['weak'])
    box = policy.extra(policy.prompts(heads),weak,decision['observation_issue']!='low_detail')[4]
    return list(box) if box else None


def verify_current(root, records):
    """Confirm that the replay exactly recovers all 26 existing same-frame additions."""
    path = root/'连续烟羽与云雾对照-0124'
    camera = load(path/'camera/index.json',PINS['camera'])
    require(load(path/'camera/plan.json',camera['plan'])['bundle']==MODEL)
    ids = load(path/'双模型/index.json',PINS['双模型'])['ids']
    for k,item in records.items():
        if item['group'] is None or item['base']:
            continue
        box = None
        if item['weak']:
            row = load(path/'双模型'/(k+'.json'),ids[k])['row']
            pair = dict(primary=[row['primary'],row['box']],secondary=[row['secondary'],row['secondary_box']])
            box = joint(item,k,pair,local(path/'camera',camera,k))
        require(box==item['joint'])


def evaluate(root,out):
    from scripts import fire_stream_policy as policy
    protocol = load(out/'protocol.json',scoring.PLAN)
    require(sha256(Path(sky.__file__).read_bytes()).hexdigest()==protocol['source'])
    preds = load(out/'predictions.json',scoring.OUTPUT)
    records = sky.records(root)
    verify_current(root,records)
    path = root/'多机位校准与夜间核验-0123/逐图复核'
    index = load(path/'index.json',INDEX)
    require(load(path/'plan.json',index['plan'])['model']==MODEL)
    choices = {}
    for a in proposals(root):
        k = a['key']
        if k not in records or records[k]['group'] is not None:
            continue
        r = records[k]
        if not r['base'] and r['weak']:
            r['joint'] = joint(r,k,a,local(path,index,k))
        decision = sky.decide(r,preds['curves'].get(k))
        require([decision['boxes'][i] for i in (0,3,4)]==
                [preds['results'][k]['boxes'][i] for i in (0,3,4)])
        choices[k] = dict(**decision,alarm=r['alarm'])
    require(len(choices)==681)
    receipt = save(out/'joint-decisions.json',dict(**sky.SCOPE,model=MODEL,
        source=sha256(Path(__file__).read_bytes()).hexdigest(),
        policy=sha256(Path(policy.__file__).read_bytes()).hexdigest(),
        predictions=scoring.OUTPUT,index=INDEX,choices=choices))
    cases = [(v,choices[v['sha256']]) for v in load(root/'外部干扰/manifest.json',sky.HARD)]
    require(all(v['truth']==0 and v['label_basis']=='publisher_confirmed_no_smoke_v2_false_positive'
                for v,r in cases))
    return dict(**sky.SCOPE,decisions=receipt,hard=scoring.controls(cases),
                same_view_hard=scoring.controls([(v,r) for v,r in cases if v['same_view_as_positive']]))


if __name__=='__main__':
    os.umask(0o077)
    root,out = map(Path,sys.argv[1:])
    print(save(out/'joint-controls.json',evaluate(root,out)))
