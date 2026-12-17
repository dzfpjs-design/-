"""Locked, image-only replay of all reference detectors on one unseen stream per camera."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from scripts import fire_bench as bench, fire_bench_report as temporal
from scripts import fire_sage as sage
from scripts.fire_onset import read, lock, serialize, fingerprint, require
from scripts.fire_plume_inputs import file_sha, partition


def intake(source):
    data = read(source/'inputs.json')
    keys = {'site','group','stamp','digest','file','size'}
    require(bool(data) and all(set(r)==keys for r in data),'Expected only camera metadata and images')
    partition(data)
    for r in data:
        f = (source/r['file']).resolve()
        require(f.is_relative_to(source.resolve()) and file_sha(f)==r['digest'],'Bad replay input')
    return data


def plan(source, folder, device):
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    spec = dict(input=file_sha(source/'inputs.json'), device=device, detect=bench._pin(),
                temporal=[temporal.TEMPORAL_MODEL,temporal.TEMPORAL_CODE],
                grid=[sage.PIN,sage.THRESHOLD], recipe={f.name:file_sha(f) for f in
                    (Path(__file__),Path(sage.__file__),Path(temporal.__file__))})
    lock(folder/'replay.json',spec)
    return fingerprint(serialize(spec))


def group_worker(root, device):
    from generic_agents.fire_compute import load_detector
    global PAIR, THIRD, VIT
    PAIR = load_detector(device)
    require((PAIR.primary.digest,PAIR.secondary.digest)==(bench.PRIMARY,bench.SECONDARY),
            'Changed detector')
    THIRD = bench.Candidate(root/'盲测/pyronear11.onnx')
    VIT = temporal.temporal_predictor(root/'盲测/temporal-model.bin',root/'新增序列/hpwren')


def analyze(job):
    root,group = job
    seq, result = [], []
    for row in group:
        frame = dict(file=row['file'],sha256=row['digest'],timestamp=row['stamp'])
        raw = bench._read(root,frame)
        detections = PAIR.analyze(raw,captured_at=datetime.fromtimestamp(row['stamp'],timezone.utc),
            scope_id='historical-only',source_id=row['site'],view_id=row['group'],threshold=bench.THRESHOLD)
        require(detections['secondary_score'] is not None,'Missing secondary detector')
        score,box = THIRD(bench._decode(raw))
        frame['prediction'] = dict(yolo11s=score,candidate_box=box)
        seq.append(frame)
        decision = VIT(seq[-20:])
        result.append(dict(key=row['digest'],primary=detections['box'] if detections['alarm'] else None,
            secondary=detections['secondary_box'] if detections['secondary_score']>=bench.THRESHOLD else None,
            dual=detections['follow_up_box'],third=box if score>=bench.THRESHOLD else None,
            scores=[detections['smoke_probability'],detections['secondary_score'],score],
            temporal=decision,alarm=detections['alarm'],alert_or_review=detections['follow_up']))
    return result


def signature(plan_id, frames, rows):
    return fingerprint(serialize([plan_id, frames, rows]))


def replay(root, folder, method, device, workers):
    require(1<=workers<=5,'Select 1 to 5 workers')
    source = (root/'新增序列/hpwren').resolve()
    records = intake(source)
    spec = plan(source,folder,device)
    cache = folder/method
    cache.mkdir(mode=0o700,exist_ok=True)
    result, queue = {}, []
    if method=='grid':
        init,worker,args = sage.init,sage.infer,(root/'SmokeyNet/smokeynet.onnx',)
        for row,prev in sage.select(records,'sequence'):
            if prev is None:
                result[row['digest']] = dict(key=row['digest'],grid=None,available=False)
            else:
                queue.append(([row['digest'],prev['digest']],(source,row,prev)))
    else:
        init,worker,args = group_worker,analyze,(root,device)
        for group in partition(records):
            queue.append(([r['digest'] for r in group],(source,group)))
    def accept(filename,keys,rows):
        expected = keys[:1] if method=='grid' else keys
        require(expected==[r['key'] for r in rows],'Incorrect frame association')
        lock(filename,dict(rows=rows,signature=signature(spec,keys,rows)))
        result.update({r['key']:r for r in rows})
    todo = []
    for keys,job in queue:
        filename = cache/(keys[0]+'.json')
        if filename.exists():
            accept(filename,keys,read(filename)['rows'])
        else:
            todo.append((filename,keys,job))
    print(method,len(records),'frames;',len(todo),'remaining jobs',flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=workers,initializer=init,initargs=args) as pool:
            for (filename,keys,job),rows in zip(todo,pool.map(worker,[t[2] for t in todo]),strict=True):
                if method=='grid':
                    rows = [dict(key=keys[0],available=True,grid=rows['best'],score=rows['peak'],
                                 regions=rows['regions'],previous=keys[1])]
                accept(filename,keys,rows)
                if method!='grid' or len(result)%40==0:
                    print(len(result),len(records),flush=True)
    rows = [result[r['digest']] for r in records]
    lock(folder/(method+'.json'),dict(rows=rows,plan=spec,sha=fingerprint(serialize(rows))))
    print('sealed',method,len(rows))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('out',type=Path)
    parser.add_argument('method',choices=['detectors','grid'])
    parser.add_argument('--device',choices=['cpu','coreml'],default='cpu')
    parser.add_argument('--workers',type=int,default=4)
    opts=parser.parse_args()
    replay(opts.root,opts.out,opts.method,opts.device,opts.workers)
