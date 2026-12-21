"""Freeze a label-free chronological model replay on the reviewed sequences."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context
import os
from pathlib import Path
import sys
import time

from scripts import fire_blind_infer as infer
from scripts import fire_cite_archive as archive
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, verified_json

SELECTION = "ee3a39e781e21890984b4e27fde6e95eb5ea1ce9b1b0166bb2fd8b1f7c54b9f2"
PLAN = dict(primary_interval_seconds=60, secondary_seconds=300, maximum_gap=120,
            collapse_seconds=120, negative_warmup_frames=3, clocks='relative', field_evidence=False,
            acceptance=False, stationary_history='reset_at_view_start', repeated_pixels='retain_and_flag')


def selection(root):
    targets = verified_json(root/'selection.json',SELECTION)
    source = archive.source
    check(targets['directory']==source.CENTRAL_SHA, "Different archive")
    with source.archive(root) as z:
        table = archive.catalog(z)
    entries = {}
    for name, group in table.items():
        key = archive.member(name)
        if key not in targets['entries']:
            continue
        info = targets['entries'][key]
        check(info['source']==[i.filename for i in group], "Missing or reordered frame")
        start = archive.stamp(group[0].filename)
        times = tuple(int((archive.stamp(i.filename)-start).total_seconds()) for i in group)
        check(list(times)==info['time'], "Camera clock changed")
        files = tuple(digest(i.filename.encode())+'.jpg' for i in group)
        entries[key] = (group,times,files)
    check(set(entries)==set(targets['entries']),"Unrecognized group")
    return entries


def sequence(folder, key, entry):
    group,times,files = entry
    hashes = tuple(archive.verified_jpeg(folder/name,item) for name,item in zip(files,group,strict=True))
    series = infer.Sequence(key,times,hashes,folder,files)
    series.identity()
    return series


def unique_origins(sequences):
    sources = {}
    repeats = 0
    for seq in sequences:
        for h in seq.hashes:
            if h in sources:
                check(sources[h]==seq.key,'Shared pixels across camera sequences')
                repeats += 1
            sources[h]=seq.key
    return repeats


def score(seq):
    started = time.monotonic()
    rows = infer.predict(seq)
    return rows,time.monotonic()-started


def replay(model_root, root, workers, wait=0):
    check(1<=workers<=8 and 0<=wait<=1800,'Invalid replay resources')
    frames = root/'frames'
    folder = root/'replay'
    folder.mkdir(mode=0o700,exist_ok=True)
    infer.private_folder(folder)
    check(not frames.is_symlink(),'Invalid frame directory')
    inputs = selection(root)
    run = infer.freeze(folder/'plan.json',dict(selection=SELECTION,recipe=infer.recipe(False),policy=PLAN,
                       code=digest(Path(__file__).read_bytes())))
    completed = {}
    costs = []
    until = time.monotonic()+wait
    with ProcessPoolExecutor(workers,mp_context=get_context('spawn'),initializer=infer.init,
                             initargs=(model_root,)) as pool:
        while len(completed)<len(inputs):
            tasks = {}
            for key,entry in inputs.items():
                if key in completed or not all((frames/n).exists() for n in entry[2]):
                    continue
                seq = sequence(frames,key,entry)
                if infer.cached(folder,seq,run) is None:
                    check(not (folder/'index.json').exists(),'Incomplete published predictions')
                    tasks[pool.submit(score,seq)] = key
                completed[key]=seq
            if not tasks and len(completed)<len(inputs):
                check(time.monotonic()<until,"Missing selected images, resume when acquisition finishes")
                time.sleep(3)
                continue
            for n,job in enumerate(as_completed(tasks),1):
                key = tasks[job]
                predictions,cost = job.result()
                path = folder/(key+'.json')
                h = infer.freeze(path,dict(id=key, run=run, rows=predictions))
                infer.freeze(path.with_suffix('.sha256'),h)
                costs.append((cost,len(predictions)))
                if n==1 or n%10==0 or n==len(tasks):
                    print('finished',len(completed)-len(tasks)+n,'of',len(inputs),
                          'worker seconds/frame',round(sum(t for t,_ in costs)/sum(n for _,n in costs),3),flush=True)
    repeats = unique_origins(completed.values())
    views = {k:infer.digest(infer.cached(folder,seq,run)) for k,seq in completed.items()}
    print(infer.freeze(folder/'index.json',dict(run=run,views=views,duplicates=repeats)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    replay(Path(sys.argv[1]),Path(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]))
