"""Compare the two pinned CPU detectors and the extra long-window cue on identical pixels.

The per-frame comparison never copies a cue into a live alert. Earlier results
are reused only after verifying the photo, clock, model revisions and outputs.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

from generic_agents import fire_compute, smoke_detector
from scripts import fire_growth_replay as replay, fire_growth_check as confirm
from scripts.fire_cite_archive import check
from scripts.fire_growth_report import evaluate
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_watch_backfill import restore
from scripts.fire_watch_timed import OFFLINE, private, rapid

BASE = dict(segments='1db2437e5fdb18f56f571e19b80db21b3626db3774fc3c68ad6ed34e774e6d5a',
            midas='97fbf053b731650bfa9b1d6eff955fc2eee340229f3020f428bd3271eea9df04')


def infer(models, key, inputs, rows):
    group,name = key.split('-',1)
    root = inputs[group]
    stream = (replay.sample(root,name) if group=='video' else
              replay.photos(root,replay.clips(root,group)[name]['frames']))
    for (i,t,image,h),r in zip(stream,rows,strict=True):
        check((i,t,h)==(r['i'],r['t_ms'],r['sha']),'Pixels or time changed')
        p,b,q,c = models._scores(image)
        check(q is not None,'Auxiliary detector unavailable')
        yield [h,p,b,q,c]


def existing(row):
    r = row['result']
    return [row['sha'],r['smoke_probability'],r['box'],r['secondary_score'],r['secondary_box']]


def combine(pred, rows, decisions):
    paths = dict(primary=[],secondary=[],dual=[],extended=[])
    for (h,p,b,q,c),r,z in zip(pred,rows,decisions,strict=True):
        check(h==r['sha']==z['sha'] and r['i']==z['i'] and r['t_ms']==z['t_ms'] and
              0<=p<=1 and 0<=q<=1,'Wrong prediction')
        extra = r['decision']['long']['box'] if z['results'].get('long')=='accepted' else None
        first,second = b if p>=.5 else None,c if q>=.5 else None
        old = first or second
        for name,value in zip(paths,(first,second,old,old or extra),strict=True):
            paths[name].append(value)
    return paths


def run(inputs,previous,base,review,pin,out,expected=None):
    private(out)
    raw,plan = confirm.sealed(base,confirm.REPLAY)
    accepted,policy = confirm.sealed(review,pin)
    check(policy['first']==confirm.REPLAY and policy['rule']==confirm.RULE,'Unrelated review')
    spec = dict(raw=confirm.REPLAY,review=pin,previous=BASE,models=rapid.PINS,threshold=.5,
                order=['primary','secondary','checked_long'],programs={p.name:digest(p.read_bytes())
                for p in map(Path,(__file__,fire_compute.__file__,smoke_detector.__file__))},**OFFLINE)
    publish(out/'plan.json',spec)
    policy_id = digest((out/'plan.json').read_bytes())
    if not expected:
        print(policy_id)
        return
    check(expected==policy_id,'Different comparison')
    historical = {g:restore(inputs[g],previous[g],replay.ORIGINS[g],h)[1] for g,h in BASE.items()}
    models = fire_compute.load_detector('cpu')
    check((models.primary.digest,models.secondary.digest)==rapid.PINS,'Wrong detector weights')

    def compare(job):
        group,name = job
        tag = group+'-'+name
        frames = confirm.read_packet(base,raw,tag)
        votes = confirm.read_packet(review,accepted,tag)
        path = out/(tag+'.json')
        if group in historical:
            values = [existing(z) for z in historical[group][name]]
        else:
            values = list(infer(models,tag,inputs,frames)) if not path.exists() else None
        if values is not None:
            publish(path,dict(plan=expected,tag=tag,predictions=values,**OFFLINE))
        h = digest(path.read_bytes())
        packet = verified_json(path,h)
        check(packet['tag']==tag and packet['plan']==policy_id and
              all(packet[k] is False for k in OFFLINE),'Bad score packet')
        paths = combine(packet['predictions'],frames,votes)
        clip = replay.clips(inputs[group],group)[name] if group!='video' else {}
        marks = ([[[v['box'] for v in o] for o in f['labels']] for f in clip['frames']] if clip else None)
        report = {label:evaluate([r['t_ms'] for r in frames],boxes,marks,clip.get('delta',0))
                  for label,boxes in paths.items()}
        return tag,dict(sha=h,frames=len(frames),paths=report,
                        primary_threshold=sum(p>=.5 for _,p,_,_,_ in packet['predictions']))

    with ThreadPoolExecutor(4) as workers:
        jobs = sorted((g,k) for g,k in plan['jobs'] if g!='extra')
        records = {}
        for tag,value in workers.map(compare,jobs):
            records[tag]=value
            print('compared',tag,value['frames'],flush=True)
    publish(out/'summary.json',dict(plan=policy_id,records=records,**OFFLINE))
    print('index',digest((out/'summary.json').read_bytes()))


if __name__=='__main__':
    a,b,c,d,base,review,pin,out,prior_midas,prior_segments,*expected = sys.argv[1:]
    run(replay.directories(*map(Path,(a,b,c,d))),dict(midas=Path(prior_midas),segments=Path(prior_segments)),
        Path(base),Path(review),pin,Path(out),*expected)
