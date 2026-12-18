"""Check the same paired candidates and locked verifier used on earlier camera-days."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import os

import numpy as np
from scripts import fire_shift_lens as shift, fire_lens_series as lens, fire_lens_verify as verify
from scripts import fire_lens_results as results, fire_dense_gallery as gallery
from scripts.fire_onset import lock,read,require,fingerprint,serialize
from scripts.fire_crop_localization import episodes
from scripts.fire_plume_inputs import file_sha,partition


def align(frames,base,decisions):
    shift.check(frames,decisions)
    rows = []
    for f,b,r in zip(frames,base,decisions,strict=True):
        require(f['digest']==b['key'],'Changed detector reference')
        extra = {name:b['base'] or box for name,box in lens.policy(r).items()}
        rows.append(dict(group=f['group'],stamp=f['stamp'],key=r['key'],lens=r,base=b['base'],**extra))
    return rows


def prepare(root,part,cache,prior):
    src,frames = shift.dataset(root,part)
    directory = root/shift.HOME/part
    spec = lens.specification(frames)
    require(spec==read(directory/'plan.json'),'Different input or algorithm')
    observed = lens.scan.read_packet(directory/'observed.json',fingerprint(serialize(spec)))
    ret = f'固定机位/双模型/{part}.json'
    base = read(root/'季节值守'/ret,prior['sources'][ret])['rows']
    rows = align(frames,base,observed)
    jobs = []
    details = {r['key']:r['lens'] for r in rows}
    for seq in partition(frames):
        for i,frame in enumerate(seq):
            info = details[frame['digest']]
            if lens.policy(info)['paired']:
                indices = lens.scan.data.history(seq,i)
                context = sorted((seq[j] for j in [*indices,i]),key=lambda f:f['stamp'])
                jobs.append((src,context,len(context)-1,info,cache))
    return rows,jobs


def response(rows):
    stats = dict(frames=len(rows),registration=dict(Counter(r['lens']['status'] for r in rows)))
    for mode in results.POLICIES:
        flagged = [r for r in rows if r[mode]]
        ev = episodes([dict(r,reported=r[mode]) for r in rows])
        stats[mode] = dict(frames=len(flagged),timestamps=[r['stamp'] for r in flagged],
            count=len(ev),extra_episodes=sum(not e['had_base'] for e in ev),
            longest_seconds=max((e['end']-e['start'] for e in ev),default=None))
    return stats


def stage(root,workers):
    path = root/shift.HOME
    cache = path/'核验'
    cache.mkdir(mode=0o700,exist_ok=True)
    modeldir = root/'原始候选核查/calibrated'
    model = read(modeldir/'model.json',verify.MODEL)
    recipe = read(modeldir/'plan.json',model['plan'])
    require(recipe==verify.cal.plan(recipe['device']),'Calibration differs')
    prior = read(root/'季节值守/对照汇总.json',gallery.PROOF)
    jobs,views = [],{}
    for part in shift.PARTS:
        frames,work = prepare(root,part,cache,prior)
        views[part] = frames
        jobs.extend(work)
    keys = [job[3]['key'] for job in jobs]
    require(len(set(keys))==len(keys),'Repeated candidate')
    plan = dict(model=verify.MODEL,proof=gallery.PROOF,keys=fingerprint(serialize(keys)),
                sources=[file_sha(Path(src)) for src in (verify.__file__,results.__file__,shift.__file__,__file__)],
                series=[file_sha(path/k/'observed.json') for k in shift.PARTS])
    lock(cache/'plan.json',plan)
    pin = fingerprint(serialize(plan))
    records = []
    with ProcessPoolExecutor(workers,initializer=verify.init) as pool:
        for item in pool.map(verify.prepare,[(*job,pin) for job in jobs]):
            records.append(item)
            if len(records)%25==0:
                print('candidate',len(records),len(jobs),flush=True)
    lock(cache/'records.json',records)
    verify.torch.set_num_threads(2)
    scores = []
    for start in range(0,len(records),60):
        batch = records[start:start+60]
        arrays = []
        for item in batch:
            file = cache/(item['key']+'.npz')
            require(file_sha(file)==item['sha'],'Damaged verifier input')
            with np.load(file,allow_pickle=False) as data:
                arrays.append((data['boxes'],data['attrs'],data['crops']))
        b,a,x = [np.stack(v) for v in zip(*arrays,strict=True)]
        output = verify.cal.ensemble(modeldir,model['files'],verify.cal.fit.stack((x,a),'cpu'))
        scores.extend(verify.cal.fit.propose(b,output.reshape(len(b),b.shape[1],5),[x['key'] for x in batch]))
    lens.scan.seal(path/'scores.json',pin,scores)
    results.combined([r for batch in views.values() for r in batch],model['cutoff'],{s['key']:s for s in scores})
    summary = {part:response(batch) for part,batch in views.items()}
    for part,info in summary.items():
        require(info['base']['timestamps']==prior['fixed'][part]['base']['timestamps'],'Reference drift')
        print(part,[(info[m]['frames'],info[m]['count']) for m in results.POLICIES],flush=True)
    lock(path/'counts.json',dict(plan=pin,model=verify.MODEL,threshold=model['cutoff'],
                                 scores=file_sha(path/'scores.json'),views=summary))
    print('summary',file_sha(path/'counts.json'))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--workers',type=int,default=5,choices=range(1,9))
    args = parser.parse_args()
    stage(args.root.resolve(),args.workers)
