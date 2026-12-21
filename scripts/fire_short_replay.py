"""Frozen, sequence-local inference on approved public short-interval image lists."""
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from multiprocessing import get_context
import os
from pathlib import Path
import sys
from time import monotonic, sleep

from scripts import fire_blind_infer as infer, fire_cite_replay as previous, fire_short_archive as archive
from scripts.fire_cite_archive import check
from scripts.fire_cite_score import RUN
from scripts.fire_occurrence_source import digest, verified_json

SELECTION = '4983f5c988ad4bdc2c73d365b902eb49b92497d5957497ed50b6f1d691590b9d'
PLAN = dict(acceptance=False, field_evidence=False, tuning=False, policy='temporal_or_two_directions',
            history='reset_at_panel_start', origins='manual_high', bounds=[0,10,30,60],
            require_no_earlier=True, maximum_iou_cutoff=.5, late_cutoff='last_clear_plus_60',
            controls='quarantined_only', splits=['train','val'], repeated='retain_and_disclose')


def selected(out):
    raw = verified_json(out/'selection.json', SELECTION)
    entries = archive.catalog(out)
    check(raw['directory'] == archive.source.CENTRAL_SHA, 'Changed archive')
    for key, panel in raw['entries'].items():
        photos = [entries[p] for p in panel['source']]
        names = tuple(digest(p.encode())+'.jpg' for p in panel['source'])
        yield key, (photos, tuple(panel['time']), names)


def evaluate(seq):
    """Keep the existing detector path. Preserve the secondary geometry returned by each call."""
    detector = infer.detector
    boxes = []

    class Recorder:
        _history = detector._history

        def analyze(self, raw, **kwargs):
            result = detector.analyze(raw, **kwargs)
            boxes.append((digest(raw), result['secondary_score'], result['secondary_box']))
            return result

    infer.detector = Recorder()
    try:
        rows = infer.predict(seq)
    finally:
        infer.detector = detector
    for row,(sha,value,box) in zip(rows,boxes,strict=True):
        check(sha == row['sha256'] and value == row['temporal']['secondary'], 'Region mismatch')
        row['secondary_box'] = box
    return rows


def replay(model_root, prior, out, workers, timeout):
    check(1<=workers<=6 and 0<=timeout<=2400, 'Invalid resources')
    store = out/'replay'
    store.mkdir(mode=0o700,exist_ok=True)
    infer.private_folder(store)
    recipe = infer.recipe(False)
    check(recipe == verified_json(prior/'replay/plan.json',RUN)['recipe'], 'Different detector build')
    policy = dict(policy=PLAN, recipe=recipe, code=digest(Path(__file__).read_bytes()), selection=SELECTION)
    run = infer.freeze(store/'plan.json', policy)
    frames = out/'frames'
    infer.private_folder(frames)
    todo = dict(selected(out))
    pending, completed = {}, {}
    until = monotonic()+timeout
    with ProcessPoolExecutor(workers,mp_context=get_context('spawn'),
                             initializer=infer.init,initargs=(model_root,)) as pool:
        while todo or pending:
            for key, entry in list(todo.items()):
                if len(pending)>=2*workers:
                    break
                if not all((frames/f).is_file() for f in entry[2]):
                    continue
                seq = previous.sequence(frames, key, entry)
                rows = infer.cached(store,seq,run)
                if rows is None:
                    check(not (store/'index.json').exists(), 'Published run is incomplete')
                    pending[pool.submit(evaluate,seq)] = seq
                else:
                    completed[key] = infer.digest(rows)
                del todo[key]
            if not pending:
                if todo:
                    check(monotonic()<until, 'Missing photos, resume after retrieval')
                    sleep(2)
                continue
            done,_ = wait(pending,return_when=FIRST_COMPLETED)
            for future in done:
                seq = pending.pop(future)
                target = store/(seq.key+'.json')
                h = infer.freeze(target,dict(id=seq.key,run=run,rows=future.result()))
                infer.freeze(target.with_suffix('.sha256'),h)
                completed[seq.key] = infer.digest(infer.cached(store,seq,run))
                if len(completed)%10==0:
                    print('completed',len(completed),flush=True)
    check(len(completed)==167, 'Incomplete replay')
    print('run', run, 'index',infer.freeze(store/'index.json',dict(run=run,views=completed)))


if __name__=='__main__':
    os.umask(0o077)
    replay(*map(Path,sys.argv[1:4]),int(sys.argv[4]),int(sys.argv[5]))
