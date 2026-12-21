"""Check where persistent nuisance tracks fall on other dates of the same named camera."""
from pathlib import Path
import os
import shutil
import sys

from scripts import fire_cite_score as cite, fire_short_archive as archive
from scripts import fire_tube_boxes as detector, fire_tube_score as scores
from scripts.fire_cite_archive import check
from scripts.fire_cite_localize import annotation
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

RESULT = '5c9091688b744017a7e2d7c515d0dedb56ec61d8896a44d6a2e7e6e60e40940c'


def intersect(reference,boxes):
    x,y,r,b = reference
    cx,cy = (x+r)/2,(y+b)/2
    return dict(max_iou=max((iou(reference,box) for box in boxes),default=0.),
                center=any(a<=cx<=c and top<=cy<=h for a,top,c,h in boxes))


def tracks(folder, key, triggers, index):
    packet = verified_json(folder/'temporal'/(key+'.json'),index['views'][key])['value']
    check(packet['key']==key and packet['run']==scores.PLAN, 'Invalid sequence')
    positions = {}
    for vote in packet['rows']:
        current = [item['current'] for item in vote['all'] if item['current']]
        if vote['t'] in triggers:
            check(current, 'Stale positions')
            positions[vote['t']] = current
    check(sorted(positions)==triggers, 'Changed nuisance positions')
    return positions


def roster(folder, root):
    review = verified_json(root/'comparison.json',detector.LEGACY)
    scoreset = verified_json(folder/'comparison.json',RESULT)
    index = verified_json(folder/'temporal/index.json',scores.INDEX)
    clocks,photos,_ = cite.validate_sources(root)
    available = [r for r in review['records'] if r['split'] in ('train','val') and r['retained']]
    controls = {}
    for row in available:
        if row['role']=='no_smoke':
            key = row['key']
            events = scoreset['nuisance'][key]['all_fresh']['triggers']
            if events:
                controls[key] = dict(camera=row['camera'],date=row['name'][:8],
                                     locations=tracks(folder,key,events,index))
    candidates = {}
    for row in available:
        if row['role']!='onset':
            continue
        refs = [k for k,v in controls.items() if row['camera']==v['camera'] and row['name'][:8]!=v['date']]
        if not refs:
            continue
        key = row['key']
        selected = []
        start = row['human']['R']
        for f,meta in zip(clocks[key]['frames'],photos[key]['frames'],strict=True):
            at = f['epoch']
            if not start<=at<=min(start+300,row['human']['group_last']):
                continue
            path = Path(f['frame'])
            check(path.parts[0] in ('train','val'), 'Different source split')
            detector.read(root,dict(file=meta['file'],sha=meta['sha256']))
            member = archive.PREFIX+str(path.parent/'labels'/path.with_suffix('.txt').name)
            selected.append(dict(file=meta['file'],member=member,seconds=at-start))
        check(selected and selected[0]['seconds']==0, 'Missing initial frame')
        candidates[key] = dict(camera=row['camera'],date=row['name'][:8],refs=refs,frames=selected)
    check(len(controls)==len(candidates)==6,'Unexpected camera roster')
    return controls,candidates


def analyze(folder,root):
    controls,candidates = roster(folder,root)
    target = folder/'views'
    for where in (target,target/'labels'):
        where.mkdir(mode=0o700,exist_ok=True)
        check(where.resolve()==where.absolute() and not where.stat().st_mode&0o077,'Private directory required')
    archive_name = 'archive-central.zip.tail'
    if not (target/archive_name).exists():
        shutil.copyfile(root/archive_name,target/archive_name)
    catalog = archive.catalog(target)
    wanted = {f['member'] for v in candidates.values() for f in v['frames']}
    valid = [catalog[k] for k in sorted(wanted) if k in catalog and catalog[k].file_size]
    check(all(k.file_size<32768 and k.compress_size<32768 for k in valid),'Oversized label')
    info = archive.fetch(target,valid,[])
    for case in candidates.values():
        boxes = [box for link in case['refs'] for group in controls[link]['locations'].values() for box in group]
        for f in case['frames']:
            mark = info.get(f['member'])
            f['position'] = None
            if mark:
                labels = reference_boxes(target,mark)
                f['position'] = [dict(box=ref,**intersect(ref,boxes)) for ref in labels]
    report = dict(controls=controls,cases=candidates,index=scores.INDEX,result=RESULT,labels=info,
                  same_physical_view_verified=False,field_evidence=False,acceptance=False,training=False)
    dest = target/'positions.json'
    publish(dest,report)
    return detector.dict_digest(dest)


def reference_boxes(target,mark):
    data = (target/'labels'/mark['file']).read_bytes()
    check(digest(data)==mark['sha256'], 'Reference changed')
    labels = [annotation(line) for line in data.splitlines() if line.strip()]
    check(labels, 'Missing region')
    return labels


POSITION = '4d439d6150a09128c8a3241c78153490144da2a1669c2c5d1cfd19adce581fd3'


def features(raw, strategy):
    """Match landscape texture, excluding image credits, prior to comparing positions."""
    import cv2
    import numpy as np
    gray = cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_GRAYSCALE)
    check(gray is not None,'Unreadable original')
    view = cv2.resize(gray,(1024,704),interpolation=cv2.INTER_AREA)
    mask = np.zeros(view.shape,dtype=np.uint8)
    mask[55:650,45:979] = 255
    check(strategy in ('orb','sift'), 'Unrecognized features')
    extractor = (cv2.ORB_create(nfeatures=1300,fastThreshold=8) if strategy=='orb'
                 else cv2.SIFT_create(nfeatures=1300,contrastThreshold=.02))
    points,desc = extractor.detectAndCompute(view,mask)
    return np.array([k.pt for k in points],dtype=np.float32),desc


def align(source, target):
    """Estimate translation, uniform scale and rotation. Reject weak or localized matches."""
    import cv2
    import numpy as np
    x,desc = source
    y,other = target
    if min(len(x),len(y))<30:
        return None
    check(desc.dtype==other.dtype, 'Incompatible feature descriptors')
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING if desc.dtype==np.uint8 else cv2.NORM_L2)
    def best(a,b):
        return {p.queryIdx:p.trainIdx for p,q in matcher.knnMatch(a,b,k=2) if p.distance<.75*q.distance}
    reverse = best(other,desc)
    links = [(i,j) for i,j in best(desc,other).items() if reverse.get(j)==i]
    if len(links)<30:
        return None
    a,b = zip(*links,strict=True)
    left,right = x[list(a)],y[list(b)]
    transform,mask = cv2.estimateAffinePartial2D(left,right,method=cv2.RANSAC,ransacReprojThreshold=3)
    if transform is None or mask is None or not np.isfinite(transform).all():
        return None
    indices = mask.ravel().astype(bool)
    good = int(indices.sum())
    if good<30 or good*2<len(links):
        return None
    points = left[indices]
    span = np.ptp(points,axis=0)
    delta = points@transform[:,:2].T+transform[:,2]-right[indices]
    error = float(np.percentile(np.linalg.norm(delta,axis=1),95))
    corners = np.array([[0.,0.],[0.,704.],[1024.,704.],[1024.,0.]])
    motion = float(np.max(np.linalg.norm(corners@transform[:,:2].T+transform[:,2]-corners,axis=1)))
    if span[0]<350 or span[1]<70 or error>3 or motion>64:
        return None
    return dict(matrix=transform.tolist(),pairs=len(links),inliers=good,residual=error,motion=motion)


def project(box, matrix):
    a,b,c,d = box
    points = [(x*1024,y*704) for x in (a,c) for y in (b,d)]
    xx,yy = [[(r*x+s*y+t)/size for x,y in points] for (r,s,t),size in zip(matrix,(1024,704),strict=True)]
    return [min(xx),min(yy),max(xx),max(yy)]


def registered(folder, root, strategy):
    import cv2
    cv2.setNumThreads(1)
    target = folder/'views'
    report = verified_json(target/'positions.json',POSITION)
    inputs = verified_json(folder/'boxes/inputs.json',scores.vit.INPUTS)
    sources = verified_json(root/'frames.json',cite.FRAMES)['entries']
    results = []
    for key,neg in report['controls'].items():
        group = [v for v in report['cases'].values() if key in v['refs']]
        if not group:
            continue
        pictures = {v['t']:v for v in inputs[key]['frames']}
        background = {t:features(detector.read(root,pictures[int(t)]),strategy) for t in neg['locations']}
        for event,case in report['cases'].items():
            if key not in case['refs']:
                continue
            names = {v['file']:v['sha256'] for v in sources[event]['frames']}
            for f in case['frames']:
                data = detector.read(root,dict(file=f['file'],sha=names[f['file']]))
                view = features(data,strategy)
                matches = []
                for stamp,prior in background.items():
                    fit = align(prior,view)
                    if fit is None:
                        continue
                    moved = [project(box,fit['matrix']) for box in neg['locations'][stamp]]
                    hits = [intersect(r['box'],moved) for r in f['position'] or []]
                    matches.append(dict(t=int(stamp),fit=fit,boxes=moved,hits=hits))
                results.append(dict(control=key,event=event,second=f['seconds'],file=f['file'],
                                    attempted=len(background),matches=matches))
        print(neg['camera'],len(results),flush=True)
    check(len(results)==31,'Incomplete same-camera checks')
    output = target/('registration.json' if strategy=='orb' else 'sift.json')
    publish(output,dict(position=POSITION,rows=results,opencv=cv2.__version__,
                        acceptance=False,field_evidence=False,training=False))
    print(detector.dict_digest(output))


def compare_fits(a, b):
    """Only count transformations of the very same pair of photos as corroboration."""
    check(len(a)==len(b), 'Camera registers differ')
    both = either = joint_pairs = disagreements = 0
    peak_error = 0.
    for left,right in zip(a,b,strict=True):
        check(all(left[k]==right[k] for k in ('file','event','second','control','attempted')),
              'Registration order mismatch')
        x,y = ({item['t']:item for item in r['matches']} for r in (left,right))
        check(len(x)==len(left['matches']) and len(y)==len(right['matches']),'Duplicate capture')
        either += bool(x or y)
        confirmed = False
        for t in x.keys() & y.keys():
            joint_pairs += 1
            # Compare the outer extent of every projected nuisance rectangle.
            diffs = [abs(u-v)*axis for c,d in zip(x[t]['boxes'],y[t]['boxes'],strict=True)
                     for u,v,axis in zip(c,d,(1024,704,1024,704),strict=True)]
            peak_error = max(peak_error,max(diffs))
            if max(diffs)>3:
                disagreements += 1
                continue
            confirmed = True
        both += confirmed
    return dict(images=len(a),either=either,both=both,joint_pairs=joint_pairs,
                disagreements=disagreements,max_box_difference_px=peak_error)


def confirm(folder):
    directory = folder/'views'
    orb = verified_json(directory/'registration.json',
                        'aa2ca3fc7ff993e1f2f5d83eda116a1a8ed42d28b0fddfe733c939f0cbf30411')
    sift = verified_json(directory/'sift.json',
                         'd44b1adc92a597f30465af0217e5a59441734f66898f5664692d8249f2f4dccc')
    check(orb['position']==sift['position']==POSITION,'Unexpected clock pairing')
    return compare_fits(orb['rows'],sift['rows'])


if __name__=='__main__':
    os.umask(0o077)
    destination,archive_root = map(Path,sys.argv[1:])
    print(analyze(destination,archive_root))
    for method in ('orb','sift'):
        registered(destination,archive_root,method)
    print(confirm(destination))
