"""Private development comparison on two public controlled-burn RGB transitions. No assumed fps."""
from argparse import ArgumentParser
from concurrent.futures import ProcessPoolExecutor
import json
from multiprocessing import get_context
from pathlib import Path

from generic_agents.smoke_sequence import _aligned,_box,_unit
from scripts import fire_rtdetr_private as rt
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

FIRST = {'train_013':188,'val_003':176}
LIMIT = {'y11n':.5,'y8s':.5,'y11s':.5,'rt':.1}


def ordered(rows):
    expected = [(s,i) for s,k in FIRST.items() for i in range(k-16,k+48)]
    result = sorted(rows,key=lambda r:(r['stream'],r['frame']))
    check([(r['stream'],r['frame']) for r in result]==expected,'Gap or duplicate in the selected frames')
    for row in result:
        check(type(row['smoke']) is bool and type(row['fire']) is bool
              and row['first_smoke']==FIRST[row['stream']] and all(_box(b) for b in row['boxes'])
              and (row['smoke'] or not row['boxes']),'Inconsistent class or box')
        if row['frame']<row['first_smoke']:
            check(not row['smoke'] and not row['fire'],'Uncertain lead-in')
        if row['frame']==row['first_smoke']:
            check(row['smoke'])
    return result


def init(package,third):
    global detectors
    from scripts import fire_lens_detect as lens, fire_bench
    lens.init()
    rt.init(package)
    detectors = dict(y11n=lens.pair.primary, y8s=lens.pair.secondary, y11s=fire_bench.Candidate(third))


def predict(job):
    from generic_agents.smoke_detector import _decode
    source,folder,plan,meta = job
    stream,index,key,file,width,height = meta
    path = source/file
    check(path.resolve().is_relative_to(source))
    raw = rt.verified(path,key)
    target = folder/(stream+'-'+str(index)+'.json')
    if not target.exists():
        image = _decode(raw)
        check(image.shape==(height,width,3),'Image dimensions changed')
        heads = {'rt':rt.predict(raw)['smoke']}
        for name,detector in detectors.items():
            p,b = detector(image)
            heads[name] = dict(score=p,box=b)
        data = dict(plan=plan,meta=meta,heads=heads)
        freeze(target,dict(data=data,sha=digest(data)))
    check(not target.is_symlink())
    item = json.loads(target.read_bytes())
    data = item['data']
    check(data['plan']==plan and data['meta']==meta and digest(data)==item['sha'] and set(data['heads'])==set(LIMIT))
    return data


def report(rows,items):
    rows = ordered(rows)
    methods = (*LIMIT,'adjacent_primary')
    scores = {s:{name:[] for name in methods} for s in FIRST}
    previous = None
    check(len(rows)==len(items))
    for row,item in zip(rows,items,strict=True):
        s,n = row['stream'],row['frame']
        check(item['meta'][:3]==[s,n,row['sha256']],'Detached output')
        boxes = {}
        for name,limit in LIMIT.items():
            head = item['heads'][name]
            check(_unit(head['score']) and (head['score']<limit or _box(head['box'])))
            boxes[name] = head['box'] if head['score']>=limit else None
        lead = boxes['y11n']
        # A frame-clock diagnostic only. Do not manufacture an acquisition time.
        pair = (previous and previous[0]==s and n==previous[1]+1 and previous[2] and lead
                and _aligned(previous[2],lead,.4))
        boxes['adjacent_primary'] = lead if pair else None
        previous = s,n,lead
        for name,b in boxes.items():
            if b:
                matched = any(_aligned(b,y,.5) for y in row['boxes'])
                scores[s][name].append((n,row['smoke'],matched,bool(row['boxes'])))
    summary = {}
    for stream in FIRST:
        source = [r for r in rows if r['stream']==stream]
        responses = {}
        for name,batch in scores[stream].items():
            hits = [n for n,_,match,_ in batch if match]
            signals = [n for n,smoke,_,_ in batch if smoke]
            responses[name] = dict(lead_in=sum(n<FIRST[stream] for n,_,_,_ in batch),
                smoke_frames=len(signals),first_smoke_response=min(signals,default=None),
                responded_without_box=sum(smoke and not labeled for _,smoke,_,labeled in batch),
                first_located=min(hits,default=None),located_frames=len(hits))
        summary[stream] = dict(first_smoke=FIRST[stream],first_box=next(
            (r['frame'] for r in source if r['boxes']),None),smoke=sum(r['smoke'] for r in source),
            with_boxes=sum(bool(r['boxes']) for r in source),methods=responses)
    return summary


def run(source,package,third,folder,receipt):
    from scripts import fire_bench, fire_fireman_source
    check(receipt==fire_fireman_source.REPORT,'Unexpected transition manifest')
    folder.mkdir(mode=0o700,exist_ok=True)
    private_folder(folder)
    raw = json.loads(rt.verified(source/'frames.json',receipt))
    rows = ordered(raw['rows'])
    inputs = [[r[k] for k in ('stream','frame','sha256','file','width','height')] for r in rows]
    plan = freeze(folder/'plan.json',dict(source=receipt,images=digest(inputs),limits=LIMIT,rt=rt.MODEL,
        weights=[fire_bench.PRIMARY,fire_bench.SECONDARY,fire_bench.CANDIDATE],
        code=[digest(Path(f).read_text()) for f in (__file__,rt.__file__)],
        acceptance=False,field_evidence=False,training=False,clock='frame_only'))
    jobs = [(source,folder,plan,r) for r in inputs]
    with ProcessPoolExecutor(4,initializer=init,initargs=(package,third),mp_context=get_context('spawn')) as pool:
        items = list(pool.map(predict,jobs))
    output = freeze(folder/'predictions.json',dict(plan=plan,items=items))
    print(freeze(folder/'score.json',dict(plan=plan,outputs=output,acceptance=False,results=report(rows,items))))


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    for key in ('source','package','third','out'):
        parser.add_argument(key,type=Path)
    parser.add_argument('receipt')
    args = parser.parse_args()
    run(args.source.resolve(),args.package.resolve(),args.third,args.out,args.receipt)
