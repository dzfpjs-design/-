"""Check the clocks and fixed-background geometry of opened camera labels only."""
from collections import Counter
from pathlib import Path
import os
import sys

from scripts import fire_cite_window as baseline
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

RESULT = 'b051e53e9fdd4c9e715a4fd45cd9be959ff25261f6bb4a08f2def9f3be166f1b'


def neighbors(record):
    h = record['human']
    frames = record['frames']
    times = [x['epoch'] for x in frames]
    left, right = times.index(h['L']),times.index(h['R'])
    check(h['group_first']<=times[left]<times[right]<=h['group_last']
          and times==sorted(set(times)),'Reversed exposure order')
    result = {'L':left,'R':right}
    check(right-left in (1,2) and all(0<times[i+1]-times[i]<=120 for i in range(left,right)),
          'Missing interval exposure')
    if right-left==2:
        result['middle']=left+1
    if times[left]>h['group_first']:
        check(left>0 and times[left]-times[left-1]<=120,'Invalid previous exposure')
        result['before'] = left-1
    if times[right]<h['group_last']:
        check(right+1<len(times) and times[right+1]-times[right]<=120,'Invalid next exposure')
        result['after'] = right+1
    return result


def load(root):
    raw = root/'首烟与连续值守实测-0130/人工核验'
    ref = root/'同机位连续观测与火场时延-0213'
    report = verified_json(ref/'first-alert.json',RESULT)
    tables = baseline.opened(raw)
    paired = baseline.annotations(ref/'端点标注',tables)
    check(paired.keys()==report['views'].keys() and len(paired)==109,'Changed camera panel')
    selected = {}
    for key in sorted(paired):
        record,images,_,_ = tables[key]
        for side,index in neighbors(record).items():
            if side in ('L','R'):
                continue
            frame = record['frames'][index]
            p = Path(frame['frame']).with_suffix('.txt')
            name = 'pyronear2025/data/'+str(p.parent/'labels'/p.name)
            check(not p.is_absolute() and '..' not in p.parts and p.parts[0] in ('train','val')
                  and name not in selected,'Duplicate or unknown neighbor')
            selected[name] = dict(key=key,side=side,at=frame['epoch'],image=images[index]['sha256'])
    return raw,report,tables,paired,selected


def acquire(root,out):
    from scripts.fire_shift_locations import acquire as fetch
    raw,_,_,_,targets = load(root)
    for name,folder in [(False,'相邻标注'),(True,'区间标注')]:
        fetch(raw,out/folder,{k:v for k,v in targets.items() if (v['side']=='middle')==name})

ADJACENT = 'd7da8aff172f22f4e9484a183c6fdcc9a0534c01a5f826baa8fe94ccb78b0732'
INTERIOR = '9573fab28bf98e99c971e02ccbae556431c3fe85341d61db37cdf0fe7cc2e4b6'


def adjacent(folder,selection,pin):
    index = verified_json(folder/'locations.json',pin)
    plan = verified_json(folder/'location-plan.json',index['plan'])
    check(plan['targets']==selection and plan['available']==sorted(index['entries']),
          'Changed neighbor list')
    result = {}
    for name,ref in selection.items():
        targets = []
        if name in index['entries']:
            path = folder/(digest(name.encode())+'.txt')
            check(path.resolve()==path.absolute(),'Linked annotation')
            raw = path.read_bytes()
            check(digest(raw)==index['entries'][name],'Changed neighboring region')
            targets = [baseline.annotation(line) for line in raw.splitlines() if line.strip()]
            check(targets,'Missing region')
        result[ref['key'],ref['side']] = targets
    return result


def envelope(boxes):
    if not boxes:
        return None
    x,y,u,v = zip(*boxes,strict=True)
    return min(x),min(y),max(u),max(v)


def matching(left,right):
    return [[i,j] for i,a in enumerate(left) for j,b in enumerate(right)
            if a and baseline.iou(a,b)>=.5]


def compare(frames,first,last):
    import cv2
    import numpy as np
    from scripts import fire_alarm_background as bg, fire_shift_match as shift
    a,b = frames[first],frames[last]
    raw = matching(a['boxes'],b['boxes'])
    report = dict(gap=b['at']-a['at'],raw=raw,warped=None,translated=None,supported=[])
    check(0<report['gap']<=120 or (first=='L' and last=='R' and 'middle' in frames
          and 0<report['gap']<=240),'Not a continuous exposure')
    if a['sha']==b['sha']:
        return dict(report,status='repeated')
    if a['image'].shape!=b['image'].shape:
        return dict(report,status='size_changed')
    cv2.setRNGSeed(42)
    matrix, evidence = bg.register(a['landmarks'],b['landmarks'])
    delta = shift.estimate(b['terrain'],a['terrain'])
    report.update(background=evidence,shift=[delta.dx,delta.dy] if delta else None)
    status = 'unregistered'
    if matrix is not None:
        scale = np.asarray(a['landmarks'].shape)
        def warp(box):
            points = bg.project(matrix,bg.corners(*box)*scale)
            if points is None:
                return None
            points = points/scale
            result = [*points.min(axis=0),*points.max(axis=0)]
            return result if min(result)>=0 and max(result)<=1 else None
        report['warped'] = matching([warp(box) for box in a['boxes']],b['boxes'])
    if delta is not None:
        report['translated'] = matching([shift.transport(box,delta) for box in a['boxes']],b['boxes'])
    if matrix is not None and delta is not None:
        # Two alignments must support the same unambiguous pair of rectangles.
        p,q = report['warped'],report['translated']
        if not a['boxes'] or not b['boxes']:
            status='missing_label'
        elif len(p)==len(q)==1 and p==q:
            report['supported']=p[0]
            status='position_supported'
        elif not p and not q:
            status='low_overlap'
        else:
            status='ambiguous'
    return dict(report,status=status)


def chain(edges,frames,direct):
    """Require the same annotated object index at each join, not just three positive pairs."""
    matches = [e['supported'] for e in edges]
    return bool(len(matches)==len(frames)-1 and all(matches) and direct['supported']
                and all(a[1]==b[0] for a,b in zip(matches,matches[1:]))
                and [matches[0][1],matches[-1][0]]==direct['supported']
                and len({v['sha'] for v in frames.values()})==len(frames))


def measure(work):
    import cv2
    import numpy as np
    from scripts import fire_alarm_background as bg, fire_shift_match as shift
    from scripts.fire_tube_boxes import read
    key,raw,source = work
    cv2.setNumThreads(1)
    frames = {}
    names = sorted(source,key=lambda k:source[k]['at'])
    for i,name in enumerate(names):
        entry = source[name]
        jpeg = read(raw,entry)
        image = cv2.imdecode(np.frombuffer(jpeg,np.uint8),cv2.IMREAD_COLOR|cv2.IMREAD_IGNORE_ORIENTATION)
        check(image is not None,'Unknown image format')
        features = bg.features(key,i,entry['at'],jpeg,envelope(entry['boxes']))
        frames[name] = dict(entry,image=image,landmarks=features,terrain=shift.prepare(image))
    edges = [compare(frames,a,b) for a,b in zip(names,names[1:])]
    direct = compare(frames,'L','R') if 'middle' in source else edges[1]
    return key,dict(edges=edges,direct=direct,chain=chain(edges,frames,direct))


def calculate(root,out):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    from scripts import fire_cite_origins as origins, fire_alarm_background as background
    from scripts import fire_shift_match as shift
    from scripts.fire_shift_packets import private
    private(out)
    raw,report,tables,paired,selection = load(root)
    previous = adjacent(out/'相邻标注',{k:v for k,v in selection.items() if v['side']!='middle'},ADJACENT)
    previous.update(adjacent(out/'区间标注',{k:v for k,v in selection.items() if v['side']=='middle'},INTERIOR))
    work,records = [],{}
    for k,marks in sorted(paired.items()):
        row,images,_,_ = tables[k]
        anchor = origins.archive_time(row['frames'])
        indices = neighbors(row)
        check('before' in indices and 'after' in indices,'Missing adjacent captures')
        source = {}
        for name,i in indices.items():
            file = images[i]
            regions = marks[name] if name in marks else previous[k,name]
            source[name] = dict(at=row['frames'][i]['epoch'],file=file['file'],sha=file['sha256'],boxes=regions)
        records[k] = dict(origin=anchor,camera=row['camera'],identity=report['views'][k]['identity'],
                          observations=source,disputed=bool(marks['L']))
        work.append((k,raw,source))
    deps = {Path(p).name:digest(Path(p).read_bytes()) for p in
            (__file__,origins.__file__,background.__file__,shift.__file__,baseline.__file__)}
    plan = dict(source=RESULT,adjacent=ADJACENT,interior=INTERIOR,code=deps,cohort=records,**baseline.OFFLINE)
    publish(out/'plan.json',plan)
    with ProcessPoolExecutor(3,mp_context=get_context('spawn')) as pool:
        for n,(k,data) in enumerate(pool.map(measure,work),1):
            records[k].update(data)
            if n%10==0:
                print('aligned',n,flush=True)
    def summary(rows):
        lefts = [v['observations']['L']['at'] for v in rows]
        return dict(views=len(rows),origin_missing=sum(v['origin'] is None for v in rows),
            origin_by_left=sum(v['origin'] is not None and v['origin']<=at for v,at in zip(rows,lefts,strict=True)),
            before_annotated=sum(bool(v['observations']['before']['boxes']) for v in rows),
            intermediate=sum('middle' in v['observations'] for v in rows),
            original_overlap=sum(bool(v['direct']['raw']) for v in rows),
            registered=Counter(v['direct']['status'] for v in rows),
            consistent_chain=sum(v['chain'] for v in rows))
    total = list(records.values())
    summary_data = dict(all=summary(total),disputed=summary([v for v in total if v['disputed']]))
    publish(out/'evidence.json',dict(plan=digest((out/'plan.json').read_bytes()),summary=summary_data,
                                     records=records,**baseline.OFFLINE))
    print('done',digest((out/'evidence.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    check(sys.argv[3:] in ([],['--labels']),'Unexpected arguments')
    (acquire if sys.argv[3:] else calculate)(Path(sys.argv[1]),Path(sys.argv[2]))
