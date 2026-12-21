"""Compare the frozen skyline decisions on opened development material only."""
from collections import Counter
from hashlib import sha256
import os
from pathlib import Path
import sys

from scripts import fire_skyline_replay as run
from scripts.fire_onset_priority import score
from scripts.fire_stream_gaps import PINS, load, require, save

OUTPUT = 'c508f23e72340e97f21e3523ce96fb30f2de7d5dfe746922cfe4527127a2f52c'
PLAN = 'f4042e671a781b1d1ce796880cb3b308ce7c0a04cc61de6e8e444211efe3fd17'


def totals(items):
    metrics = {}
    for arm in run.ARMS:
        metrics[arm] = {field:sum(i[arm][field] for i in items) for field in items[0][arm]}
    changes = {}
    for arm in run.ARMS[1:]:
        changes[arm] = {field:{delta:[i['number'] for i in items if i[arm][field]-i['current'][field]==sign]
                               for delta,sign in [('added',1),('lost',-1)]}
                        for field in ('hit','clean','accurate_first')}
    return dict(n=len(items),totals=metrics,changes=changes)


def controls(items):
    metrics = {}
    for i,arm in enumerate(run.ARMS):
        shown = [v for v,r in items if r['boxes'][i]]
        extra = [v for v,r in items if r['boxes'][i] and not r['alarm']]
        counts = Counter(v['site'] for v in extra)
        metrics[arm] = dict(alerts=len(shown),additional=len(extra),by_site=dict(counts),
                            additional_groups=len({v['group'] for v in extra}))
    return dict(n=len(items),alarms=sum(r['alarm'] for v,r in items),metrics=metrics)


def compare(root, out):
    plan = load(out/'protocol.json',PLAN)
    require(plan['source']==sha256(Path(run.__file__).read_bytes()).hexdigest())
    archive = load(out/'predictions.json',OUTPUT)
    require(archive['plan']==PLAN and set(plan['keys'])==archive['curves'].keys())
    predictions = archive['results'].copy()
    known = run.records(root)
    require(known.keys()==predictions.keys())
    for k,v in known.items():
        expected = run.decide(v,archive['curves'].get(k))
        require(predictions[k]==dict(**expected,image=k,alarm=v['alarm'],stamp=v['stamp']))
    french = root/'档案时钟与首烟-0110/法国'
    refs = load(french/'labels.json',PINS['labels'])
    days = {r['key']:r['day'] for r in load(french/'inventory.json',PINS['inventory'])['groups']
            if not r['excluded']}
    ordered = sorted(refs,key=lambda x:(days[x['key']],x['frames'][0]['sha256']))
    previous = load(root/'连续烟羽与云雾对照-0124/camera-score.json',PINS['score'])['result']
    cases = []
    subset = []
    for num,group in enumerate(ordered,1):
        frames = group['frames']
        rows = [predictions.pop(f['sha256']) for f in frames]
        require(all(known[r['image']]['group']==group['key'] for r in rows))
        cases.append(dict(number=num,**{arm:score(rows,frames,i) for i,arm in enumerate(run.ARMS)}))
        if group['key'] in previous['separate_groups']:
            subset.append(cases[-1])
    require(len(cases)==92 and len(subset)==16)
    for rows,ref in ((cases,'all'),(subset,'separate')):
        checks = totals(rows)['totals']
        for arm,base in [('current','base'),('joint','joint')]:
            expected = previous[ref]['full'][base]['total']
            require(all(v==expected[k] for k,v in checks[arm].items() if k in expected))
    negatives = load(root/'外部干扰/manifest.json',run.HARD)
    require(all(v['truth']==0 and v['label_basis']=='publisher_confirmed_no_smoke_v2_false_positive'
                for v in negatives))
    items = [(v,predictions.pop(v['sha256'])) for v in negatives]
    require(not predictions and len(items)==681)
    # The controls lack local temporal cues. Joint decisions cannot be evaluated on this panel.
    hard = controls(items)
    same = controls([(v,r) for v,r in items if v['same_view_as_positive']])
    for data in (hard,same):
        for arm in ('joint','joint_sky'):
            del data['metrics'][arm]
    return dict(**run.SCOPE,predictions=OUTPUT,all=totals(cases),separate=totals(subset),
                hard=hard,same_view_hard=same,groups=cases)


if __name__=='__main__':
    os.umask(0o077)
    root,out = map(Path,sys.argv[1:])
    print(save(out/'comparison.json',compare(root,out)))
