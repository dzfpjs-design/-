"""Deterministic PyroNear site/date selections; never run inference on the images."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from pathlib import Path

from scripts.fire_external_fetch import FRENCH, REVISION, archive, fetch, save, select, sha

DELAYS = (300,600,900)
FORMAT = '%Y-%m-%dT%H-%M-%S'


def annotation(raw):
    result = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        label,*coords = line.split()
        if label!='1' or len(coords)!=4:
            raise ValueError('Unexpected class or fields')
        x,y,w,h = map(float,coords)
        corners = x-w/2,y-h/2,x+w/2,y+h/2
        if (w<=0 or h<=0 or any(not math.isfinite(v) or not -.00001<=v<=1.00001 for v in corners)):
            raise ValueError('Invalid YOLO bounds')
        result.append([max(0.,min(1.,v)) for v in corners])
    return result


def history(t, ordered):
    """Use older images from exactly the same partner, view and civil day."""
    windows=[]
    for delay in DELAYS:
        options=[]
        for entry in ordered:
            dt = int((t-entry[0]).total_seconds())
            if abs(dt-delay)<=45:
                options.append((bool(entry[2]),abs(dt-delay),entry))
        if not options:
            return None
        windows.append(min(options)[2])
    return windows


def plan(root, images):
    records=defaultdict(list)
    invalid=0
    for stem,item in sorted(images.items()):
        partner,view,date=FRENCH.fullmatch(stem).groups()
        stamp = datetime.strptime(date, FORMAT)
        if not 7<=stamp.hour<=18:
            continue
        try:
            boxes=annotation((root/'labels'/(stem+'.txt')).read_text())
        except ValueError:
            invalid+=1
            continue
        records[partner,view,date[:10],item.filename.split('/')[2]].append((stamp,stem,boxes))
    candidates=[]
    for (partner,view,day,split), group in records.items():
        site=partner+'_'+view.rsplit('-',1)[0]
        for t,stem,boxes in group:
            if not boxes or t.hour<8:
                continue
            refs=history(t,group)
            if not refs:
                continue
            occupied=sum(bool(r[2]) for r in refs)
            recent=any(0<(t-r[0]).total_seconds()<255 and r[2] for r in group)
            ids=[stem]+[r[1] for r in refs]
            delay=[int((t-r[0]).total_seconds()) for r in refs]
            rank=[occupied,recent,sum(abs(a-b) for a,b in zip(delay,DELAYS)),stem]
            candidates.append(dict(day=day,site=site,view=view,partner=partner,
                published_split=split,ids=ids,delay=delay,rank=rank))
    return dict(revision=REVISION,invalid_annotations=invalid,sequences=len(records),
                candidates=sorted(candidates,key=lambda v:v['rank']))


def choose(candidates, count):
    """One target per day, prefer separated dates and underrepresented sites."""
    chosen=[]
    sites=Counter()
    dates=[]
    cameras=Counter()
    for _ in range(count):
        available=[]
        for c in candidates:
            day=datetime.fromisoformat(c['day'])
            if day in dates:
                continue
            adjacent=any(abs((day-other).days)<2 for other in dates)
            occupied,recent,drift,token=c['rank']
            key=(adjacent,sites[c['site']],occupied,recent,cameras[c['view']],drift,token)
            available.append((key,c))
        if not available:
            break
        row=min(available,key=lambda pair:pair[0])[1]
        chosen.append(row)
        dates.append(datetime.fromisoformat(row['day']))
        sites[row['site']]+=1
        cameras[row['view']]+=1
    return chosen


def propagation(root):
    """Look for exact adjacent copies and constant-speed interpolation, not provenance."""
    by_day=defaultdict(list)
    for path in sorted((root/'labels').glob('*.txt')):
        partner,view,date=FRENCH.fullmatch(path.stem).groups()
        boxes=annotation(path.read_text())
        by_day[partner,view,date[:10]].append((datetime.strptime(date,FORMAT),path.stem,
                                               [v for box in boxes for v in box]))
    flags=defaultdict(set)
    repeated=linear=eligible=0
    for group in by_day.values():
        for (a,first,x),(b,second,y) in zip(group,group[1:]):
            if not x or not y or (b-a).total_seconds()>900:
                continue
            eligible+=1
            if x==y:
                flags[second].add('identical_to_previous')
                repeated+=1
        for (a,_,x),(b,second,y),(c,_,z) in zip(group,group[1:],group[2:]):
            elapsed=(c-a).total_seconds()
            if not x or not len(x)==len(y)==len(z) or x==z or elapsed>900:
                continue
            ratio=(b-a).total_seconds()/elapsed
            if all(abs(i+(k-i)*ratio-j)<1e-7 for i,j,k in zip(x,y,z)):
                flags[second].add('linear_between_neighbours')
                linear+=1
    return flags, dict(eligible_adjacent_pairs=eligible,exact_pairs=repeated,linear_triplets=linear)


def describe(root, token, flags):
    import cv2
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_fixed_view import camera_view
    name='frames/'+token+'.jpg'
    raw=(root/name).read_bytes()
    img=_decode(raw)
    stamp=FRENCH.fullmatch(token).group(3)
    seconds=int((datetime.strptime(stamp,FORMAT)-datetime(1970,1,1)).total_seconds())
    row=dict(file=name,sha256=sha(raw),source_time=stamp,timestamp=seconds,
             timezone=None,time_basis='source_wall_clock_unknown_offset',
             width=img.shape[1],height=img.shape[0])
    tag=(root/'labels'/(token+'.txt')).read_bytes()
    boxes=annotation(tag.decode())
    truth=dict(boxes=boxes,bbox=boxes[0] if boxes else None,truth=1 if boxes else None,
               source_label_sha256=sha(tag),annotation_flags=sorted(flags.get(token,set())))
    small=cv2.resize(cv2.cvtColor(img,cv2.COLOR_BGR2GRAY),(320,180),interpolation=cv2.INTER_AREA)
    return row,truth,camera_view(None,img),small.astype('float32')


def manifest(root, picks):
    import cv2
    import numpy as np
    from generic_agents.smoke_fixed_view import same_background
    cv2.setNumThreads(1)
    flags,stats=propagation(root)
    inputs,answers=[],[]
    id_map=defaultdict(list)
    groups=defaultdict(list)
    for chosen in picks:
        frames=[describe(root,stem,flags) for stem in chosen['ids']]
        target,label,scene,thumb=frames[0]
        day=chosen['day']
        group=chosen['partner']+'_'+chosen['view']+'_'+day
        output=dict(**target,group=group,fire_id='FR-'+day,origin='pyronear/wildfires2025',
            source_date=day,site=chosen['site'],view=chosen['view'],partner=chosen['partner'],
            split='external',published_split=chosen['published_split'],
            event_identity='unverified_camera_date',history=[])
        for row,_,view,small in frames[1:]:
            dt=target['timestamp']-row['timestamp']
            output['history'].append(dict(**row,dt=dt,same_background=bool(same_background(scene,view)),
                same_pixels=scene.pixels_sha256==view.pixels_sha256,
                near_repeat=bool(np.abs(thumb-small).mean()<=1)))
        refs=output['history']
        if [r['dt'] for r in refs]!=chosen['delay']:
            raise ValueError('History timestamp mismatch')
        output.update(pair_file=refs[0]['file'],pair_dt=refs[0]['dt'],
            same_background=all(r['same_background'] for r in refs),
            unique_images=len({info[2].pixels_sha256 for info in frames})==4)
        for row,_,v,_ in frames:
            id_map[v.pixels_sha256].append(row['file'])
        groups[chosen['site']].append(output)
        inputs.append(output)
        answers.append(dict(file=target['file'],sha256=target['sha256'],**label,
            history=[dict(file=v[0]['file'],**v[1]) for v in frames[1:]]))
    for group in groups.values():
        for row in group:
            row['repeat_view_dates']=sorted(r['source_date'] for r in group
                if r!=row and r['view']==row['view'])
            row['possible_same_event_dates']=sorted(r['source_date'] for r in group
                if r!=row and abs(r['timestamp']-row['timestamp'])<=72*3600)
    combined=[]
    for row,truth in zip(inputs,answers):
        combined.append(dict({**row,**truth},
            history=[{**a,**b} for a,b in zip(row['history'],truth['history'])]))
    stats.update(totals=len(inputs),sites=len(groups),views=len(set(r['view'] for r in inputs)),
        published_split=dict(Counter(r['published_split'] for r in inputs)),
        dates=len(set(r['source_date'] for r in inputs)),same_background=sum(r['same_background'] for r in inputs),
        exact_duplicate_frames=[v for v in id_map.values() if len(v)>1],
        near_repeats=sum(any(f['near_repeat'] for f in r['history']) for r in inputs),
        possible_same_event_dates=sum(bool(r['possible_same_event_dates']) for r in inputs),
        target_copy_flags=sum(bool(r['annotation_flags']) for r in answers),
        unmarked_histogram=dict(Counter(sum(not h['boxes'] for h in r['history']) for r in answers)))
    for name,data in [('inputs',inputs),('annotations',answers),('manifest',combined),('quality',stats)]:
        save(root/(name+'.json'),data)
    return stats


def build(root,count):
    from scripts.fire_external_fetch import CENTRAL_SHA
    with archive(root) as zf:
        labels=select(zf,'.txt')
        images=select(zf,'.jpg')
        if len(images)!=33636 or images.keys()!=labels.keys():
            raise ValueError('Incomplete French archive index')
        fetch(root,zf,labels,'.txt')
        picks=choose(plan(root,images)['candidates'],count)
        if len(picks)!=count:
            raise ValueError('Not enough distinct dates')
        save(root/'selection.json',picks)
        subset={stem:images[stem] for pick in picks for stem in pick['ids']}
        fetch(root,zf,subset,'.jpg')
    stats=manifest(root,picks)
    files=['inputs','annotations','selection','manifest','quality']
    lock=dict(revision=REVISION,central_sha256=CENTRAL_SHA,
        files={name+'.json':sha((root/(name+'.json')).read_bytes()) for name in files},
        code={file.name:sha(file.read_bytes()) for file in
              [Path(__file__),Path(__file__).with_name('fire_external_fetch.py')]})
    save(root/'lock.json',lock)
    return stats


if __name__=='__main__':
    import fcntl
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('--count',type=int,default=64,choices=range(1,101))
    options=parser.parse_args()
    options.directory.mkdir(parents=True,exist_ok=True)
    with (options.directory/'fetch.lock').open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        build(options.directory,options.count)
