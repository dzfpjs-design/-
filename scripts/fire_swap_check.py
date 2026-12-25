"""Current/near swap on opened four-frame crops. No training, rescoring of live alerts or blind data."""
from pathlib import Path
import sys

from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder

RULE = 'd30fef7cd74701c9dd6d7d4c0cc224d6b1c079c340797dd0d708bb0945292638'
FORECASTS = '59dddf6c995b0bf16aa18780c7a512cf5b196d54ff87419a44b438c0f86db079'
SCORES = '2944e88acbf98b6ee5bc8a61b9df66c28067baf7fc91fe0ee444179da84ad34b'
INPUTS = 'eb9bcc2d783e641f076c4875f0383ba543940cdbf1e752d8dd8f3f0e10feb50f'
PARTS = ('timeline','fresh','extra','watch','clear')
# Only numerical replay tolerance, never a changed detection threshold.
EPS = 2e-5


def decision(dual,plain,contrast):
    """Never veto a preexisting signal. No new location may come from the swapped input."""
    if dual:
        return dual
    return plain if plain and contrast > 0 else None


def compare_prediction(peak,winner,merged,limit):
    check(peak['box']==winner['original'] and merged and merged['score']>limit,
          'Missing or misaligned forward proposal')
    score = abs(merged['score']-winner['score'])
    edge = max(abs(x-y) for x,y in zip(merged['box'],winner['box'],strict=True))
    check(max(score,edge)<=EPS,'Forward replay differs')
    return score,edge


def history_indices(seq,i,refs):
    check(len(refs)==3 and i>refs[0]>refs[1]>refs[2]>=0,'Missing or noncausal history')
    indices = [i,*refs]
    rows = [seq[k] for k in indices]
    check(all(a['group']==b['group'] and a['stamp']>b['stamp'] and a['size']==b['size']
              for a,b in zip(rows,rows[1:])) and len({x['digest'] for x in rows})==4,
          'Incompatible historical pictures')
    return indices


def prepare(root,folder,signed,rule,base,ready,part):
    import numpy as np
    from scripts import fire_bounds_eval as e, fire_focus_crops as crops
    data = crops.data
    path = folder/part
    src,images = e.source(root,part)
    raw = crops.images_only(images)
    packet = e.read(path/'bounds.json')
    check(packet['sha']==signed==e.pin(packet['records']) and
          packet['signature']==e.pin(dict(rule=rule,inputs=ready)) and e.pin(raw)==ready['input'],
          'Changed source or forecast')
    by_group = e.read(path/'scan/index.json',ready['scan'])
    files = e.read(path/'crops/index.json',ready['crops'])
    index = {f['key']:f for f in files}
    check(len(index)==len(files)==ready['rows'])
    results,selected,prepared = [],{},[]
    for frame,reading,item in zip(raw,base,packet['records'],strict=True):
        check(frame['digest']==reading['key']==item['key'] and all(
            frame[k]==reading[k]==item[k] for k in ('group','stamp')),'Wrong source identity')
        dual = reading['dual']
        if item['plain'] and not dual:
            winner = item['candidates'][0]
            check(winner['box']==item['plain'] and winner['score']>rule['limit'])
            selected[item['key']] = winner
        results.append(dict(key=item['key'],group=item['group'],stamp=item['stamp'],
                            dual=dual,plain=dual or item['plain']))
    for seq in data.partition(raw):
        scan = crops.archive(path/'scan',seq)
        check(e.pin(scan)==by_group[crops.key(seq)])
        for i,info in enumerate(scan):
            key = info['key']
            if key not in selected:
                continue
            winner = selected.pop(key)
            found = [(j,p) for j,p in enumerate(info['peaks']) if p['box']==winner['original']]
            check(len(found)==1,'Ambiguous peak')
            j,peak = found[0]
            refs = data.prior(seq,i)
            check(refs and refs==info['refs'],'Inconsistent history')
            indices = history_indices(seq,i,refs)
            originals = [crops.decode(src,seq[k]) for k in indices]
            offsets = [np.zeros(2)]+[data.translate(v[1],originals[0][1]) for v in originals[1:]]
            check(all(v is not None for v in offsets),'Registration failed')
            rect = crops.region(peak['box'])
            patches = [crops.crop(frame[0],shift,rect) for frame,shift in zip(originals,offsets,strict=True)]
            x = crops.channels(patches)
            entry = index[key]
            saved = (path/'crops'/entry['file']).resolve()
            check(saved.is_relative_to((path/'crops').resolve()) and data.file_sha(saved)==entry['sha']
                  and entry['record']==e.pin(info),'Changed forward cache')
            check(np.array_equal(np.load(saved,allow_pickle=False)[j],x),'Rebuilt pixels differ')
            prepared.append((dict(key=key,refs=[seq[k]['digest'] for k in refs],peak=peak,winner=winner),x,patches))
    check(not selected,'Missing candidates')
    return results,prepared


def replay(root,folder,out,rule):
    import numpy as np
    from scripts import fire_bounds_eval as e, fire_focus_crops as crops
    check(e.PARTS==PARTS)
    signed = e.read(folder/'forecasts.json',FORECASTS)
    baselines = {p:e.baseline(root,p) for p in PARTS}
    settings = {p:e.read(folder/p/'ready.json') for p in PARTS}
    check(e.pin({p:dict(baseline=e.pin(baselines[p]),settings=settings[p]) for p in PARTS})==INPUTS)
    model,identity = e.load(folder,rule['device'])
    check(identity==rule)
    prepared,streams = [],{}
    for part in PARTS:
        streams[part],proposals = prepare(root,folder,signed[part],rule,baselines[part],settings[part],part)
        prepared.extend(proposals)
    check(len(prepared)==len({i['key'] for i,x,p in prepared})==252)
    check(len({r['key'] for part in PARTS for r in streams[part]})==sum(map(len,streams.values()))==4767)

    forward = e.outputs(model,np.stack([x for info,x,patches in prepared]),rule['device'])
    evidence = []
    for (item,x,patches),response in zip(prepared,forward,strict=True):
        merged = e.trainer.merge(item['peak'],response[:5])
        a,b = compare_prediction(item['peak'],item['winner'],merged,rule['limit'])
        evidence.append(dict(**item,score_error=a,edge_error=b,forward=response[0]))
    proof = freeze(out/'forward.json',dict(rule=RULE,inputs=INPUTS,forecasts=FORECASTS,rows=evidence))
    print('forward',len(evidence),proof,flush=True)

    # Same crop, anchor, camera and normalized coordinate frame. Change only temporal order.
    reversed_x = np.stack([crops.channels([near,now,mid,far])
                           for _,_,(now,near,mid,far) in prepared])
    reverse = e.outputs(model,reversed_x,rule['device'])
    contrasts = {item['key']:dict(swapped=response[0],delta=item['forward']-response[0])
                 for item,response in zip(evidence,reverse,strict=True)}
    for part in PARTS:
        for item in streams[part]:
            contrast = contrasts.get(item['key'])
            check(bool(contrast)==bool(item['plain'] and not item['dual']))
            item['swap'] = decision(item['dual'],item['plain'],contrast['delta'] if contrast else None)
    pin = freeze(out/'predictions.json',dict(forward=proof,controls=contrasts,streams=streams))
    return streams,pin


def evaluate(root,streams,existing):
    from scripts import fire_bounds_eval as e
    from scripts.fire_onset_rank import iou
    summary = {}
    for part,rows in streams.items():
        daily = part in ('watch','clear')
        if not daily:
            if part=='timeline':
                labels = e.source(root,part)[1]
            elif part=='fresh':
                labels = e.read(root/'新增序列/hpwren/truth/labels.json',e.LABELS)
            else:
                labels = e.read(root/'首分钟补标/extra/truth/labels.json',e.TRUTH)
            rows = e.join(rows,labels)
        scores = {}
        for kind in ('dual','plain','swap'):
            if daily:
                data = dict(frames=sum(bool(v[kind]) for v in rows),runs=len(e.spans(rows,kind)))
                if kind!='swap':
                    check(data==existing[part][kind])
            else:
                data = e.assess(rows,kind)
                if kind!='swap':
                    check(data==existing[part]['all'][kind],'Original scores not reproduced')
                first = {}
                for item in rows:
                    if item[kind]:
                        first.setdefault(item['group'],item)
                delays = [r['seconds'] for r in first.values() if 0<=r['seconds']<=60 and
                          any(iou(r[kind],target)>=.5 for target in r['truth'])]
                data.update(first_prompt_early=len(delays),first_prompt_under_60=sum(t<60 for t in delays))
            scores[kind] = data
        summary[part] = scores
    return summary


def run(root,out):
    import cv2
    import torch
    from scripts import fire_bounds_eval as e, fire_focus_crops as crops
    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    folder = root/'烟羽边界精修'
    rule = e.read(folder/'decision-rule.json',RULE)
    out.mkdir(mode=0o700,exist_ok=True)
    private_folder(out)
    plan = dict(rule=RULE,inputs=INPUTS,signed=FORECASTS,scores=SCORES,
                code={p.name:e.data.file_sha(p) for p in map(Path,(
                    __file__,e.__file__,crops.__file__,crops.data.__file__))},
                torch=str(torch.__version__),opencv=cv2.__version__,delta_above=0,
                acceptance=False,field_evidence=False,training=False)
    recipe = freeze(out/'plan.json',plan)
    streams,pin = replay(root,folder,out,rule)
    scores = evaluate(root,streams,e.read(folder/'scores.json',SCORES))
    print('receipt',freeze(out/'result.json',dict(plan=recipe,predictions=pin,parts=scores,acceptance=False)))


if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
