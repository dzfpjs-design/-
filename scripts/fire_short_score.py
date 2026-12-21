"""Paired timing on high-confidence panels, keeping disputed controls outside operational FAR."""
from collections import Counter
from pathlib import Path
import os
import sys

from scripts import fire_cite_agreement as agreement, fire_cite_score as score
from scripts import fire_short_replay as replay, fire_short_archive as archive
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

TRUTH = 'c047624fe10005b911fe579adfb9ca31cea7660e46efecc2e0d4c7fba9041eb2'
IMAGES = 'ec0c2d2a0684b17e9189e83fd272a3072b7cd94ed63b2332c2b2085672d0f512'
BOXES = '1461d0874cb02fbc1761514c35576ab77b128b33d633ee26853a6abbfa9b81fa'
RUN = 'f56bef16721adf7cd90f6f6ddf4c817ea58715554fde9c5f2702da9d89f5ad4c'
INDEX = 'f7d3d7802f621a28c3469a73c1913b9ebccde5896a2aa880f7373ed86c5e3ac9'
ARMS = ('yolo11n','yolov8s','temporal','smokeynet','supplement')
PRIOR = {
    '外部烟羽/inputs.json':'e3892ae81eac56873a5205926358dee40e081384ca868fa3e9c24f4f20150761',
    '追加日期/inputs.json':'8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f',
    '档案时钟与首烟-0110/法国/inputs.json':'0f479655674346100017db052aeedccf6c0b1ef2a7e28eac6c5b382a7c3f4426',
    '外部干扰/manifest.json':'1e5438b0f5286b9b1af57a10346129b932be509a4b7f1ac40e6a6a251dd8545c',
    '外部干扰/gupo.json':'78c8620c867a86fa45c3b91b7299c0a8ae73af71c1a360c237db9f5fef642a91',
}


def pixels_of(path, sha):
    from PIL import Image
    check(digest(path.read_bytes())==sha, 'Image content changed')
    with Image.open(path) as im:
        check(im.format=='JPEG' and im.width*im.height<=16_000_000, 'Bad frame')
        return digest(f'{im.size}'.encode()+im.convert('RGB').tobytes())


def earlier(root):
    hashes, pixels, clocks = set(), set(), set()
    for name,pin in PRIOR.items():
        for item in verified_json(root/name,pin):
            for frame in item.get('frames',[item, *item.get('history',[])]):
                sha = frame['sha256'] if 'sha256' in frame else frame['digest']
                path = (root/name).parent/frame['file']
                camera = archive.source.FRENCH.fullmatch(path.stem)
                if camera:
                    stamp = archive.manual.stamp(archive.clock(path.name))
                    clocks.add((camera[2],stamp))
                else:
                    member = frame['member']
                    check(member.startswith((archive.PREFIX+'train/gupo-',archive.PREFIX+'test/gupo-')),
                          'Unknown previous site')
                    stamp = archive.manual.stamp(archive.clock(member))
                    check(stamp==frame['timestamp'], 'Previous clock drift')
                    clocks.add((member.split('/')[3],stamp))
                    if member.startswith(archive.PREFIX+'test/'):
                        # Legacy development metadata only. Never reopen a test photograph.
                        hashes.add(sha)
                        continue
                if sha not in hashes:
                    pixels.add(pixels_of(path,sha))
                    hashes.add(sha)
    return hashes, pixels, clocks


def rectangles(name, data):
    # Preserve source-specific classes. Treat the geometry as independent of the onset vote.
    french = archive.source.FRENCH.fullmatch(Path(name).stem)
    areas = []
    for row in data.decode('ascii').splitlines():
        cls,x,y,w,h = map(float,row.split())
        check(cls==(1 if french else 0), 'Unexpected label domain')
        a,b,c,d = x-w/2,y-h/2,x+w/2,y+h/2
        check(-1e-6<=a<c<=1.000001 and -1e-6<=b<d<=1.000001, 'Invalid source coordinates')
        areas.append([max(a,0),max(b,0),min(c,1),min(d,1)])
    check(areas, 'Empty nonempty annotation')
    return areas


def predictions(row):
    decisions = score.decisions(row,.5)
    extra = agreement.supplement(row,row['secondary_box'])
    check(not decisions['alarm'] or decisions['temporal'], 'Primary was not preserved')
    decisions['supplement'] = decisions['temporal'] or extra
    boxes = {k:(row[k] or {}).get('box') for k in ('yolo11n','temporal','smokeynet')}
    boxes['yolov8s'] = row['secondary_box']
    boxes['supplement'] = row['secondary_box'] if extra else boxes['temporal']
    return {k:dict(hit=decisions[k],box=boxes[k] if decisions[k] else None) for k in ARMS}


def episode(frames, arm, left, right):
    stamps = [f['t'] for f in frames]
    check(stamps == sorted(set(stamps)) and 0<right-left<=60 and
          [t for t in stamps if left<=t<=right]==[left,right], 'Invalid boundary')
    point = next(f for f in frames if f['t']==right)
    window = [f for f in frames if right<=f['t']<=left+60]
    votes = [f['methods'][arm]['hit'] for f in frames]
    result = score.onset(stamps,votes,dict(L=left,R=right,group_first=stamps[0],group_last=stamps[-1]))
    hit = next((f for f in window if f['methods'][arm]['hit']),None)
    check(result['by_L60'] == (hit is not None), 'Timing disagreement')
    clean = result['clean_L60']
    def overlap(frame):
        candidate = frame['methods'][arm]['box']
        return any(iou(candidate,ref)>=.5 for ref in frame['refs'])
    ready = not result['prior_unavailable'] and result['evaluated_at_R']
    return dict(ready=ready, paired=clean and ready, paired_aligned=clean and ready and overlap(hit),
                at_R=point['methods'][arm]['hit'] is True, early=result['early'],
                available_R=result['evaluated_at_R'],
                available=any(f['methods'][arm]['hit'] is not None for f in window),
                prior_missing=result['prior_unavailable'], in_window=hit is not None,
                clean=clean, strictly_before=clean and hit['t']<left+60,
                first_aligned=clean and overlap(hit),
                any_aligned=clean and any(f['methods'][arm]['hit'] and overlap(f) for f in window),
                from_R_10=clean and hit['t']-right<=10, from_R_30=clean and hit['t']-right<=30,
                by_L_10=clean and hit['t']-left<=10, by_L_30=clean and hit['t']-left<=30,
                first_missing_reference=clean and not hit['refs'])


def history_flags(stamps, left):
    check(len(stamps)>=2 and stamps==sorted(set(stamps)) and left in stamps,'Invalid history')
    high = max(b-a for a,b in zip(stamps,stamps[1:]))<=20
    recent = [t for t in stamps if left<=t<=left+60]
    full = recent[-1]>=left+40 and all(b-a<=20 for a,b in zip(recent,recent[1:]))
    return dict(continuous_20=high, sampled_minute=full,
                extends_to_deadline=stamps[-1]>=left+60)


def case_summary(frames, meta):
    if meta['kind']!='primary':
        check(meta['kind']=='no_visible_smoke','Unrecognized control')
        return dict(boxes=sum(bool(f['refs']) for f in frames),
                    methods={arm:dict(positive=sum(f['methods'][arm]['hit'] is True for f in frames),
                                      available=sum(f['methods'][arm]['hit'] is not None for f in frames))
                             for arm in ARMS})
    left,right = meta['left'],meta['right']
    a,b = (next(f for f in frames if f['t']==t) for t in (left,right))
    flags = history_flags(meta['times'],left)
    return dict(**flags,left_box=bool(a['refs']),right_box=bool(b['refs']),
                identical_pair=a['pixels']==b['pixels'],short=right-left<=20,
                methods={arm:episode(frames,arm,left,right) for arm in ARMS})


def collect(root, out):
    truths = verified_json(out/'truth.json',TRUTH)
    labels = verified_json(out/'boxes.json',BOXES)['entries']
    images = verified_json(out/'images.json',IMAGES)['entries']
    seen, old_pixels, clocks = earlier(root)
    prior_days = {(cam,t//86400) for cam,t in clocks}
    index = verified_json(out/'replay/index.json',INDEX)
    plan = verified_json(out/'replay/plan.json',RUN)
    check(index['run']==RUN and plan['policy']==replay.PLAN and plan['selection']==replay.SELECTION
          and plan['code']==digest(Path(replay.__file__).read_bytes()), 'Changed inference contract')
    panels = {}
    counts = Counter()
    for key,params in replay.selected(out):
        seq = replay.previous.sequence(out/'frames',key,params)
        data = replay.infer.cached(out/'replay',seq,RUN)
        check(data and replay.infer.digest(data)==index['views'][key], 'Changed frozen packet')
        meta = truths['entries'][key]
        frames = []
        for member,t,item in zip(params[0],meta['times'],data,strict=True):
            name = member.filename
            photo = images[name]
            check(archive.manual.stamp(archive.clock(name))==t==meta['times'][0]+item['epoch']
                  and item['sha256']==photo['sha256'] and photo['file']==digest(name.encode())+'.jpg',
                  'Time or input changed')
            pixels = pixels_of(out/'frames'/photo['file'],photo['sha256'])
            refs = []
            if name in truths['labels']:
                mark = labels[truths['labels'][name]]
                raw = (out/'labels'/mark['file']).read_bytes()
                check(digest(raw)==mark['sha256'], 'Changed label')
                refs = rectangles(name,raw)
            frames.append(dict(t=t,file=photo['file'],pixels=pixels,known=item['sha256'] in seen,
                               old_pixels=pixels in old_pixels, old_time=(meta['camera'],t) in clocks,
                               refs=refs,methods=predictions(item)))
            counts[pixels] += 1
        panels[key] = dict(meta=meta,frames=frames,prior=any(f['known'] for f in frames),
                           results=case_summary(frames,meta))
    mark_overlap(panels,counts,prior_days)
    check(len(panels)==167 and sum(counts.values())==1175, 'Incomplete data')
    return panels


def mark_overlap(panels, counts, prior_days):
    def days(view):
        return {(view['meta']['camera'],f['t']//86400) for f in view['frames']}
    by_day = Counter(day for view in panels.values() for day in days(view))
    by_split = {name:set().union(*(days(v) for v in panels.values() if v['meta']['split']==name))
                for name in ('train','val')}
    for view in panels.values():
        view['prior_day'] = bool(days(view) & prior_days)
        view['prior_pixels'] = any(f['old_pixels'] for f in view['frames'])
        view['prior_time'] = any(f['old_time'] for f in view['frames'])
        view['shared_day'] = any(by_day[d]>1 for d in days(view))
        view['cross_split'] = bool(days(view) & by_split['train'] & by_split['val'])
        view['duplicate'] = any(counts[f['pixels']]>1 for f in view['frames'])



def summary(cases):
    positives = [v for v in cases if v['meta']['kind']=='primary']
    conflict = [v for v in cases if v['meta']['kind']!='primary']
    labels = ('prior','prior_pixels','prior_time','prior_day','shared_day','duplicate','cross_split')
    clear = [v for v in positives if not any(v[k] for k in labels)]
    counts = {k:sum(v[k] for v in positives) for k in labels}
    def stats(group):
        by_arm = {}
        for arm in ARMS:
            rows = [v['results']['methods'][arm] for v in group]
            by_arm[arm] = {k:sum(r[k] for r in rows) for k in rows[0]} if rows else {}
        return dict(count=len(group),methods=by_arm)
    basic = {key:sum(v['results'][key] for v in positives)
             for key in ('short','sampled_minute','continuous_20','identical_pair','extends_to_deadline',
                         'left_box','right_box')}
    return dict(**basic,**counts,
                earlier_frames=sum(f['known'] for v in cases for f in v['frames']),
                all=stats(positives), isolated_camera_days=stats(clear),
                isolated_short=stats([v for v in clear if v['results']['short']]),
                without_file_repeats=stats([v for v in positives if not v['prior'] and not v['duplicate']]),
                short_pairs=stats([v for v in positives if v['results']['short']]),
                sampled=stats([v for v in positives if v['results']['sampled_minute']]),
                without_identical_endpoints=stats([v for v in positives if not v['results']['identical_pair']]),
                train=stats([v for v in positives if v['meta']['split']=='train']),
                val=stats([v for v in positives if v['meta']['split']=='val']),
                disputed=stats(conflict), disputed_boxes=sum(v['results']['boxes'] for v in conflict),
                disputed_panels_with_boxes=sum(v['results']['boxes']>0 for v in conflict))


def run(root, out):
    panels = collect(root,out)
    results = summary(list(panels.values()))
    target = out/'paired.json'
    publish(target,dict(results=results, panels=panels, run=INDEX, truth=TRUTH, sources=PRIOR,
                        acceptance=False, field_evidence=False, training=False))
    print(digest(target.read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    run(*map(Path,sys.argv[1:]))
