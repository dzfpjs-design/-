"""Match published manual boundaries to opened French development stills only."""
from collections import Counter
import csv
from datetime import datetime, timezone
from hashlib import sha256
import io
import os
from pathlib import Path
import sys
from zipfile import ZipFile

from scripts import fire_skyline_replay as sky
from scripts import fire_skyline_replay_score as previous
from scripts.fire_stream_gaps import PINS, load, match, require, save

ZIP = 'c27636cea9102ca073b7e5792a4cf554d6880c20dd5273eb82213c29b38ce5ed'
MEMBER = 'CITE-R_eval_protocol_bundle/protocols/events/icel_trainval_lr_manual_review_v1.csv'
REVIEW = '03d150b57e7b906405e6f774d5efdc14030cb6e4954220400bd80eee78165b9d'
ARMS = ('alarm','current','joint','joint_sky')


def stamp(text):
    # Encode the source wall clock consistently with the French archive. No timezone inference.
    dt = datetime.strptime(text,'%Y-%m-%d %H:%M:%S')
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def manual(folder):
    archive = folder/'人工核验/CITE-R_reproducibility_v1.0.1.zip'
    require(archive.resolve()==archive.absolute())
    with archive.open('rb') as stream:
        checksum = sha256()
        while block:=stream.read(1<<20):
            checksum.update(block)
        require(checksum.hexdigest()==ZIP)
        with ZipFile(stream) as content:
            entry, = [item for item in content.infolist() if item.filename==MEMBER]
            require(entry.file_size==279413)
            raw = content.read(entry)
    require(sha256(raw).hexdigest()==REVIEW)
    rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
    require(len(rows)==595 and all(row['source_group']=='non-FIgLib' and row['reviewer_type']=='visual_adjudication'
            and row['adjudication_version']=='v1_2026-09-11' for row in rows))
    return rows


def align(reviews, groups):
    # Never borrow the closest frame, even if only one second away.
    index = {}
    for group in groups:
        for f in group['frames']:
            camera,clock = Path(f['file']).stem.split('_')[1:]
            t = datetime.fromtimestamp(f['stamp'],timezone.utc).strftime('%Y-%m-%dT%H-%M-%S')
            require(t==clock and (camera,f['stamp']) not in index)
            index[camera,f['stamp']] = group['key']
    seen, paired = set(), {}
    for row in reviews:
        times = [stamp(t) for t in row['panel_times'].split('|')]
        require(times==sorted(set(times)) and len(times)==int(row['panel_count']))
        keys = {(row['camera_id'],t) for t in times}
        require(not keys & seen)
        seen.update(keys)
        found = {index[k] for k in keys if k in index}
        if found:
            key, = found
            require(key not in paired and row['camera_id']==row['sequence_name'] and row['official_split']=='train')
            paired[key] = row,times
    return paired


def classify(row, times, available):
    if row['manual_decision']!='valid_interval':
        return dict(kind=row['manual_decision'])
    left,right = [int(row['human_'+p+'_panel'])-1 for p in 'LR']
    require(0<=left<right<len(times) and right==left+1)
    start,end = times[left],times[right]
    role = {'primary_interval':'primary','sensitivity_interval':'sensitivity'}.get(row['recommended_use'],'excluded')
    if start not in available or end not in available:
        role = 'missing_endpoint'
    elif end-start>60:
        role = 'wide'
    elif any(start<t<end for t in available):
        role = 'intervening'
    return dict(kind=role,left=start,right=end,span=end-start,shift=end-stamp(row['official_transition_R_time']))


def decision(row,arm):
    if arm=='alarm':
        return row['boxes'][0] if row['alarm'] else None
    return row['boxes'][sky.ARMS.index(arm)]


def measure(frames,reference,arm):
    left,right = reference['left'],reference['right']
    prompts = [t for t,(r,_) in sorted(frames.items()) if decision(r,arm)]
    earlier = [t for t in prompts if t<=left]
    within = [t for t in prompts if right<=t<right+60]
    # L < actual onset <= R. By L+60 is the conservative endpoint.
    robust = bool(within and within[0]<=left+60)
    return dict(at_right=right in prompts,at_left=left in prompts,pre=bool(earlier),
                by_right_minute=bool(within),by_left_minute=robust,clean=robust and not earlier,
                located=any(t<=left+60 and match(decision(frames[t][0],arm),frames[t][1])>=.50 for t in within))


def summarize(cases):
    return dict(n=len(cases), **{arm:{k:sum(r['metrics'][arm][k] for r in cases)
                for k in ('at_right','at_left','pre','by_right_minute','by_left_minute','clean','located')}
                for arm in ARMS})


def compare(root,folder):
    french = root/'档案时钟与首烟-0110/法国'
    groups = load(french/'inputs.json',sky.FRANCE)
    labels = load(french/'labels.json',PINS['labels'])
    marks = {f['sha256']:f['boxes'] for g in labels for f in g['frames']}
    require(len(groups)==len(labels)==92 and len(marks)==584)
    predictions = load(folder/'天空分割/predictions.json',previous.OUTPUT)['results']
    history = load(root/'独立事件与预警核验-0129/弱烟定位/predictions.json',sky.HISTORY)['groups']
    paired = align(manual(folder),groups)
    require(len(paired)==92)
    cases = []
    for group in groups:
        key = group['key']
        row,times = paired[key]
        frames = {}
        for f,old in zip(group['frames'],history[key],strict=True):
            k = f['sha256']
            sky.read(french/f['file'],k)
            pred = predictions[k]
            require(pred['image']==old['image']==k and pred['stamp']==old['stamp']==f['stamp']
                    and pred['alarm']==old['alarm'] and pred['boxes'][:2]==old['boxes'][:2])
            frames[f['stamp']] = pred,marks[k]
        first = min(t for t,v in frames.items() if v[1])
        require(first==stamp(row['official_transition_R_time'])==times[int(row['official_transition_R_panel'])-1])
        ref = classify(row,times,frames)
        shared = sorted(frames.keys() & set(times))
        entry = dict(group=key,confidence=row['confidence'],matched=len(shared),first_box=first,**ref)
        if ref['kind'] in ('primary','sensitivity'):
            entry.update(left_box=bool(frames[ref['left']][1]),right_box=bool(frames[ref['right']][1]),
                         metrics={arm:measure(frames,ref,arm) for arm in ARMS})
        elif ref['kind']=='starts_positive':
            entry.update(first_matched=times[0] in frames,lead=first-times[0] if times[0] in frames else None)
        elif ref['kind']=='no_visible_smoke':
            entry.update(marked=sum(bool(frames[t][1]) for t in shared),
                         prompts={arm:sum(bool(decision(frames[t][0],arm)) for t in shared) for arm in ARMS})
        cases.append(entry)
    unclear = [e for e in cases if e['kind']=='no_visible_smoke']
    positive = [e['lead'] for e in cases if e.get('first_matched')]
    return dict(**sky.SCOPE,source=REVIEW,archive=ZIP,opened=previous.OUTPUT,cases=cases,
                counts=dict(Counter(e['kind'] for e in cases)),matched=sum(e['matched'] for e in cases),
                earlier_first_panel=dict(matched=len(positive),earlier=sum(v>0 for v in positive)),
                conflicts=dict(n=len(unclear),frames=sum(v['matched'] for v in unclear),
                    boxes=sum(v['marked'] for v in unclear),
                    prompts={arm:sum(v['prompts'][arm] for v in unclear) for arm in ARMS}),
                **{kind:summarize([e for e in cases if e['kind']==kind]) for kind in ('primary','sensitivity')})


if __name__=='__main__':
    os.umask(0o077)
    root,folder = map(Path,sys.argv[1:])
    out = folder/'法国起点'
    out.mkdir(exist_ok=True,mode=0o700)
    print(save(out/'comparison.json',compare(root,folder)))
