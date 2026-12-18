"""Freeze independent ALERTWildfire predictions without reading labels. Never connect to a live feed."""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import os

from scripts import fire_plume_inputs as source,fire_feature_maps as maps
from scripts.fire_onset import read,require,fingerprint,serialize

COLLECTION = '待核独立视频-1218'
OUTPUT = '局部烟羽复核/美国独立机位'
INPUTS = '7e70c1d8d3b76b50fe4b763a616c5992867e173457b026323ec9bfd56bc65b46'
FROZEN = 'cc6c45cdd926d12a7e03acb43555f681126afd8c67b8870df69fb5fe59b2e9ec'


def records(root):
    raw = read(root/COLLECTION/'inputs.json',INPUTS)
    require(all(set(r)=={'site','stamp','digest','file','size','group'} for r in raw),'Unblinded input')
    return source.partition(raw)


def images(folder,rows):
    for item in rows:
        path = (folder/item['file']).resolve()
        require(path.is_relative_to(folder.resolve()),'Unsafe file')
        yield maps.checked(path,item['digest'])


def reference(args):
    from generic_agents.fire_compute import load_detector
    from scripts import fire_season_reference as old
    root,pin,key,batch,skip = args
    target = root/OUTPUT/'reference'/(key+'.json')
    if not target.exists():
        model = load_detector('cpu')
        require((model.primary.digest,model.secondary.digest)==(old.PRIMARY,old.SECONDARY),'Weights changed')
        results = []
        for r,blob in zip(batch,images(root/COLLECTION,batch),strict=True):
            # Camera-local archive time, no cross-station synchronization assumption.
            stamp = datetime.fromtimestamp(r['stamp'],timezone.utc)
            p = model.analyze(blob,captured_at=stamp,scope_id='archive',source_id=r['site'],view_id=r['group'])
            require(p['secondary_score'] is not None,'Missing secondary detector')
            result = dict(key=r['digest'],base=p['follow_up_box'],primary=p['box'],secondary=p['secondary_box'],
                          score=p['smoke_probability'],aux=p['secondary_score'],alarm=p['alarm'],kind=p['category'])
            results.append(result)
        maps.seal(target,dict(plan=pin,rows=results[skip:]))
    data = read(target)
    require(data['plan']==pin and [r['key'] for r in data['rows']]==[r['digest'] for r in batch[skip:]],
            'Invalid reference checkpoint')
    return data['rows']


def inputs(seq,index):
    """Use every other capture, in order. Never round a 29 second interval to 30."""
    if index < 10:
        return []
    ids = list(range(index-10,index+1,2))
    samples = [seq[i] for i in ids]
    if (any(x['group']!=samples[0]['group'] or x['size']!=samples[0]['size'] for x in samples)
            or len({r['digest'] for r in samples}) != 6
            or samples[-1]['stamp']-samples[0]['stamp'] > 480
            or any(not 30<=b['stamp']-a['stamp']<=150 for a,b in zip(samples,samples[1:]))):
        return []
    return ids


def review(root,pin):
    import torch
    from functools import lru_cache
    from scripts import fire_peak_eval as scoring
    from scripts.fire_peak_eval import peaks
    device = 'mps'
    require(scoring.SELECTED==FROZEN,'Changed review')
    recipe,models = scoring.frozen(root,device)
    motion,_ = peaks.fit.load(root,device)
    observed = set()
    for part in peaks.PARTS:
        rows,_ = peaks.clips.read(root,part)
        observed.update(x['digest'] for x in rows)
    outputs = []
    with torch.inference_mode(), ThreadPoolExecutor(7) as pool:
        for seq in records(root):
            require(not any(r['digest'] in observed for r in seq),'Repeated original photo')
            path = root/OUTPUT/'series'/(seq[0]['digest']+'.json')
            if not path.exists():
                @lru_cache(maxsize=140)
                def image(i):
                    return source.image(root/COLLECTION,seq[i])
                def encode(ids):
                    return peaks.clips.encode([image(i) for i in ids]) if ids else None
                series = []
                for offset in range(0,len(seq),36):
                    batch = seq[offset:offset+36]
                    ids = [inputs(seq,i) for i in range(offset,offset+len(batch))]
                    clips = list(pool.map(encode,ids))
                    items = [dict(key=r['digest'],state=('ok' if im is not None else 'unstable' if h else 'history'))
                             for r,im,h in zip(batch,clips,ids,strict=True)]
                    candidates = peaks.generate(path.parent,items,clips,motion,device)
                    chips = [peaks.decode(path.parent,c) for c in candidates if c['peaks']]
                    scores = scoring.run_batch(candidates,chips,recipe,models,device)
                    for s,h in zip(scores,ids,strict=True):
                        s['refs']=[seq[i]['digest'] for i in h[:-1]]
                    series.extend(scores)
                maps.seal(path,dict(plan=pin,rows=series))
                image.cache_clear()
            saved = read(path)
            require(saved['plan']==pin and len(saved['rows'])==len(seq),'Wrong clip resume plan')
            for i,r in enumerate(saved['rows']):
                ids = inputs(seq,i)
                require(seq[i]['digest']==r['key'] and r['refs']==[seq[k]['digest'] for k in ids[:-1]],
                        'Wrong clip or changed reference')
            outputs.extend(saved['rows'])
    return outputs


def score(root,mode):
    import cv2
    cv2.setNumThreads(1)
    dest=root/OUTPUT
    code=[source.file_sha(Path(__file__)),source.file_sha(Path(source.__file__))]
    if mode=='base':
        import onnxruntime
        from scripts import fire_season_reference as baseline
        from generic_agents import smoke_detector,smoke_fixed_view,smoke_sequence
        spec = dict(weights=[baseline.PRIMARY,baseline.SECONDARY],ort=onnxruntime.__version__)
        modules = [baseline,smoke_detector,smoke_fixed_view,smoke_sequence]
    else:
        from scripts import fire_peak_eval as scoring
        modules=[scoring,scoring.train,scoring.peaks]
        spec = dict(frozen=FROZEN,device='mps',torch=str(scoring.torch.__version__))
    code.extend([source.file_sha(Path(module.__file__)) for module in modules])
    pin=maps.seal(dest/(mode+'-plan.json'),dict(inputs=INPUTS,cv=cv2.__version__,code=code,**spec))
    entries=records(root)
    if mode=='base':
        tasks = [(root,pin,window[skip]['digest'],window,skip) for seq in entries
                 for window,skip in baseline.windows(seq)]
        outputs=[]
        with ProcessPoolExecutor(8) as pool:
            for i,rows in enumerate(pool.map(reference,tasks)):
                outputs.extend(rows)
                if i%25==0:print(mode,len(outputs),flush=True)
    else:
        outputs=review(root,pin)
    require([r['key'] for r in outputs]==[r['digest'] for seq in entries for r in seq],'Incomplete run')
    print(mode,len(outputs),maps.seal(dest/(mode+'.json'),dict(plan=pin,rows=outputs)))


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('mode',choices=('base','review'))
    args=cli.parse_args()
    score(args.root.resolve(),args.mode)
