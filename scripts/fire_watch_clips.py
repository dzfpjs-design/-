"""New intervals in previously opened Project X videos, never a new-fire count.

Select from the ten frozen clocks and the corresponding public label files only.
No video decoding before selection, no holdout access, no detectors or live writes.
"""
from collections import Counter
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from scripts import fire_projectx_clock as clock, fire_projectx_source as source
from scripts.fire_blind_infer import check, digest, freeze

OPENED = '877b2377b4cb6d1c754faebf3da477afc57bb905c3e830f233a467cee7e5940a'
LIMIT = 60
KINDS = ('label', 'unknown')
RULES = dict(limit=LIMIT, min_frames=2, step_ms=6000, reset_ms=2000, priority_ms=[1000,2000],
             exclude_radius=80, mask_bottom=26, width=1920, height=1080, quality=95,
             shifts='native-minus-offset', out_of_range='exclude',
             label='visible_at_every_offset', unknown='empty_at_every_offset')
OFFLINE = dict(acceptance=False, field_evidence=False, training=False)


def sources(raw, prior):
    # Reconstruct the original ten-only order without reading any other annotation XML.
    opened = clock.read(raw/'opened.json', OPENED)
    archive = clock.read(raw/'originals/index.json', clock.INDEX)
    plan = clock.read(raw/'originals/plan.json', archive['plan'])
    saved = {p.stem:json.loads(p.read_bytes()) for p in (raw/'originals').glob('*.json')
             if re.fullmatch('[a-f0-9]{64}', p.stem) and not p.is_symlink()}
    check(digest(saved)==archive['rows'] and len(saved)==10, 'Changed opened videos')
    entries = {v['id']:v for v in saved.values()}
    stamps = clock.read(prior/'index.json', clock.CLOCK_PIN)
    thumbs = {t['id']:t for t in opened['records']}
    check(opened['reserve_from']==2017 and len(thumbs)==149 and
          set(entries)==set(stamps['clocks'])=={k for k,_ in plan['subset']} and
          len(entries)==len(plan['subset'])==10, 'Invalid development subset')
    known = []
    with ZipFile(source.Window(sorted(source.inputs(raw)))) as z:
        approved = {digest(Path(n).stem):n for n in z.namelist() if n.endswith('.mp4.xml')
                    and digest(Path(n).stem) in entries}
        check(set(approved)==set(entries))
        for key, thumb in plan['subset']:
            item = entries[key]
            check(thumb==thumbs[key]['frame']==item['frame'] and
                  int(thumbs[key]['day'][:4])<2017 and not item['same_bytes'])
            path = approved[key]
            xml = z.read(path)
            count, size, labels = clock.frames.label(xml)
            name = Path(path).stem
            member = z.getinfo('smokenet-projectx/raw_data/'+name)
            values = clock.read(prior/key/'clock.json', stamps['clocks'][key])
            frames = values['frames']
            delta = len(frames)-count
            first = min(labels)
            check(size==(1280,720) and item['source_size']==[1920,1080] and
                  item['label_count']==count and item['source_count']==len(frames) and
                  values['video']==item['video'] and first==thumbs[key]['first_label'] and
                  name.startswith(thumbs[key]['day']) and 0 <= delta <= 7 and
                  [i for i,row in enumerate(frames) if row[2]]==list(range(first-80, first+81)),
                  'Inconsistent native index')
            known.append(dict(name='project%02d'%sorted(entries).index(key), key=key, thumb=thumb,
                              file=name, raw=values['video'], video=[member.header_offset],
                              first=first, count=count, delta=delta, labels=labels, frames=frames,
                              xml=sha256(xml).hexdigest(), clock=stamps['clocks'][key]))
    return known,stamps['versions']


def choose(frames, first, thumb, delta, labels):
    """Split on every exclusion, pose, clock, support or coverage boundary."""
    times = Counter(clock.ticks(v[0]) for _,v,_ in frames if v)
    groups = {kind:[] for kind in KINDS}
    cut = Counter()
    prior = None
    for i, (_, s, old) in enumerate(frames):
        t = clock.ticks(s[0]) if s else None
        support = sum(bool(labels.get(i-d)) for d in range(delta+1))
        reason = None
        if old or abs(i-first)<=RULES['exclude_radius']+delta or abs(i-thumb)<=delta:
            reason = 'previous'
        elif i < delta or i >= len(frames)-delta:
            reason = 'outside'
        elif t is None:
            reason = 'unreadable'
        elif times[t] != 1:
            reason = 'clock_repeat'
        elif support not in (0,delta+1):
            reason = 'mixed'
        if reason:
            cut[reason]+=1
            prior = None
            continue
        kind = 'label' if support else 'unknown'
        if prior is not None:
            gap = 10*(t-prior[0])
            if gap<=0 or gap>RULES['step_ms']:
                reason = 'clock_gap'
            elif prior[1] != s[1]:
                reason = 'pose_change'
            elif prior[2] != kind:
                reason = 'support_change'
            if reason:
                cut[reason]+=1
        if prior is None or reason:
            groups[kind].append([])
        groups[kind][-1].append((i,t))
        prior = (t,s[1],kind)
    selected = {}
    for kind, runs in groups.items():
        def rank(window):
            gaps = [10*(b[1]-a[1]) for a,b in zip(window,window[1:])]
            good = [RULES['priority_ms'][0]<=dt<=RULES['priority_ms'][1] for dt in gaps]
            longest = streak = 0
            for yes in good:
                streak = streak+1 if yes else 0
                longest = max(longest,streak)
            return (len(window),sum(good),longest,-sum(dt>2000 for dt in gaps),-window[0][0])
        windows = (r[a:a+LIMIT] for r in runs if len(r)>=RULES['min_frames']
                   for a in range(max(1,len(r)-LIMIT+1)))
        segment = max(windows,key=rank,default=[])
        selected[kind]=dict(indices=[i for i,_ in segment],runs=len(runs),
                            longest=max(map(len,runs),default=0),shortfall=LIMIT-len(segment))
    return selected,dict(cut)


def plan_for(items,versions):
    data = {}
    for row in items:
        selected, boundaries = choose(row['frames'],row['first'],row['thumb'],row['delta'],row['labels'])
        data[row['name']] = dict(raw=row['raw'], xml=row['xml'], clock=row['clock'],
                                 thumb=row['thumb'], first=row['first'], delta=row['delta'],
                                 selected=selected,boundaries=boundaries)
    return dict(rules=RULES,clips=data, versions=versions,opened=OPENED, originals=clock.INDEX,
                clocks=clock.CLOCK_PIN, source_pins=source.RANGES, code={
                    p.name:source.file_hash(p) for p in
                    map(Path,(__file__,clock.__file__,clock.frames.__file__,source.__file__))}, **OFFLINE)


def exposure(row, i, start, previous):
    stamp,pose = row['frames'][i][1]
    t = 10*(clock.ticks(stamp)-start)
    gap = None if previous is None else t-previous
    check(t>=0 and (gap is None or 0<gap<=RULES['step_ms']))
    labels = [row['labels'].get(i-d,[]) for d in range(row['delta']+1)]
    check(all(b['box'][3] <= 1054/1080 for a in labels for b in a), 'Label touches clock strip')
    return dict(i=i, t_ms=t, stamp=stamp, gap_ms=gap, pose=pose,
                reset=gap is None or gap>RULES['reset_ms'], labels=labels)


def part(item, kind, selection, receipts):
    frames = []
    indices = selection['indices']
    if not indices:
        return None
    start = clock.ticks(item['frames'][indices[0]][1][0])
    for i in indices:
        value = exposure(item,i,start,frames[-1]['t_ms'] if frames else None)
        check(all(bool(group)==(kind=='label') for group in value['labels']))
        frames.append(dict(**value,**receipts[i]))
    check(len({f['pose'] for f in frames})==1)
    return dict(source=item['name'],kind=kind,delta=item['delta'],pose=frames[0]['pose'],
                frames=frames, shortfall=selection['shortfall'])


def decode(raw, item, selected, out, reader):
    indices = {i for data in selected.values() for i in data['indices']}
    targets = {}
    for i, frame, strip in clock.stream(clock.cached_video(raw,item)):
        if reader is None:
            reader = clock.Grid(strip)
        pts, stamp, prior = item['frames'][i]
        check(frame.pts==pts, 'Changed stream order')
        if i not in indices:
            continue
        check(not prior and reader.read(strip)==stamp, 'Clock or pose differs')
        img = frame.to_image()
        img.paste((0,0,0),(0,1054,1920,1080))
        buf = io.BytesIO()
        img.save(buf,format='JPEG', quality=RULES['quality'], subsampling=0)
        name = f"{item['name']}-{i}.jpg"
        sha = clock.save(out/name, buf.getvalue())
        targets[i] = dict(file=name,sha256=sha)
    check(i+1==len(item['frames']) and targets.keys()==indices,'Incomplete raw coverage')
    return reader, targets


def export(raw,items,out,plan,pin):
    import av,numpy,PIL
    check(plan['versions']==[av.__version__,PIL.__version__,numpy.__version__], 'Changed decoder')
    result = {}
    reader = None
    for item in items:
        selected = plan['clips'][item['name']]['selected']
        reader, targets = decode(raw,item,selected,out,reader)
        for kind in KINDS:
            record = part(item,kind,selected[kind],targets)
            if record:
                result[item['name']+'-'+kind] = record
        print(item['name'],len(targets),flush=True)
    return freeze(out/'index.json',dict(plan=pin,clips=result, **OFFLINE))


def verify(items,out,plan,pin,index):
    data = clock.read(out/'index.json',index)
    check(data['plan']==pin and all(data[k] is False for k in OFFLINE))
    before = {sha for row in items for _,_,sha in row['frames'] if sha}
    count = Counter()
    for item in items:
        for kind, selected in plan['clips'][item['name']]['selected'].items():
            if not selected['indices']:
                continue
            key = item['name']+'-'+kind
            receipts = {}
            for i in selected['indices']:
                name = f"{item['name']}-{i}.jpg"
                f=out/name
                check(not f.is_symlink() and f.is_file() and f.stat().st_size<=12*1024*1024)
                sha = source.file_hash(f)
                check(sha not in before, 'Historical picture reused')
                receipts[i]=dict(file=name,sha256=sha)
            clip = data['clips'].pop(key)
            check(clip==part(item,kind,selected,receipts), 'Changed window')
            count[kind] += len(clip['frames'])
    check(not data['clips'], 'Unexpected window')
    print('verified',dict(count))


def main(root,out,mode,*pins):
    raw = root/'固定分区内的高清定位-0109/SmokeNet'
    prior = root/'档案时钟与首烟-0110/原片'
    check(out.resolve()==out.absolute(),'Unexpected directory alias')
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    clock.prepare(out)
    items, versions = sources(raw,prior)
    plan = plan_for(items,versions)
    manifest = out/'plan.json'
    if mode=='plan' and not pins:
        print('plan',freeze(manifest,plan))
        return
    check(digest(plan)==pins[0] and clock.read(manifest,pins[0])==json.loads(json.dumps(plan)),
          'Plan or corpus changed')
    if mode=='export' and len(pins)==1:
        print('index',export(raw,items,out,plan,pins[0]))
    elif mode=='verify' and len(pins)==2:
        verify(items,out,plan,*pins)
    else:
        raise ValueError('Expected plan, export PLAN or verify PLAN INDEX')


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])
