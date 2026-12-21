"""Compare sealed motion decisions against native CVAT offsets only after replay."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import os
import sys

import cv2
import numpy as np

from scripts import fire_growth_check as review, fire_growth_replay as replay
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish
from scripts.fire_stream_gaps import iou
from scripts.fire_watch_timed import OFFLINE, photo, private

REASONS = {
    'bounds':'可比范围不完整。','contrast':'该区域的明暗反差大，不符合微烟特征。',
    'texture':'该区域有明显的纹理边缘。','change':'短时亮度变化过大或参照不足。',
    'pending':'同一位置还需要更多连续画面支持。','accepted':'同一位置持续出现微弱扩散，建议核对原图。',
    'warming':'可比较的历史画面还不够。','searched':'没有持续、集中的扩散迹象。',
    'duplicate':'画面重复，已重新观察。','clock':'拍摄时间不连续，已重新观察。',
    'repeated':'近期画面重复，暂停判断。','rate':'本帧距上次抽样不足一秒。',
    'view':'机位或背景发生变化，已重新观察。','gap':'观测中断，已重新观察。'}


def point_inside(box, ref):
    return bool(box and ref[0]<=(box[0]+box[2])/2<=ref[2] and ref[1]<=(box[1]+box[3])/2<=ref[3])


def evaluate(times, boxes, marks, delta):
    check(len(times)==len(boxes)>0 and all(b>a for a,b in zip(times,times[1:])), 'Invalid time series')
    result = dict(count=sum(b is not None for b in boxes))
    if marks is None:
        return result
    check(len(times)==len(marks) and all(len(m)==delta+1 for m in marks),'Wrong references')
    offsets = []
    for z in range(delta+1):
        start = next((t for t,m in zip(times,marks) if m[z]),None)
        if start is None:
            continue
        hits,centers,early,wrong = [],[],[],[]
        for t,box,groups in zip(times,boxes,marks):
            if not box:
                continue
            if t<start:
                early.append(t-start)
            refs = groups[z]
            if any(point_inside(box,b) for b in refs):
                centers.append(t-start)
            if any(iou(box,b)>=.5 for b in refs):
                hits.append(t-start)
            elif refs:
                wrong.append(t-start)
        offsets.append(dict(start_ms=start,full_minute=times[-1]-start>=60000,
                            earlier=len(early),overlap=len(hits),centers=len(centers),missed_box=len(wrong),
                            first_ms=min(hits,default=None),first_center_ms=min(centers,default=None),
                            within=any(h<=60000 for h in hits),
                            first_is_correct=bool(hits and not early and not any(x<hits[0] for x in wrong))))
    check(len(offsets) in (0,delta+1),'Incomplete offset coverage')
    if offsets:
        result['offsets']=offsets
    return result


def compare(rows, results, frames, delta):
    times,marks,latency = [],[] if frames else None,[]
    decisions = {k:[] for k in ['long','short','checked_long','checked_short']}
    searched = Counter()
    check(frames is None or len(rows)==len(frames),'Wrong input count')
    for n,(row,item) in enumerate(zip(rows,results,strict=True)):
        check(all(item[k]==row[k] for k in ('i','sha','t_ms')),'Crossed evidence')
        if frames:
            f=frames[n]
            check((f['i'],f['t_ms'],f['sha256'])==(row['i'],row['t_ms'],row['sha']),'Wrong photo')
            marks.append([[b['box'] for b in view] for view in f['labels']])
        times.append(row['t_ms'])
        latency.append(item['compute_us'])
        for lane in ('long','short'):
            vote = row['decision'].get(lane,{})
            if 'reference_ms' in vote:
                check(vote['reference_ms']<row['t_ms'],'Future reference')
                searched[lane]+=1
            box = vote.get('box')
            allowed = item['results'].get(lane)=='accepted'
            check(not allowed or (box and not item['results'].get('repeated')),'Missing first pass')
            decisions[lane].append(box)
            decisions['checked_'+lane].append(box if allowed else None)
    stats = {k:evaluate(times,v,marks,delta) for k,v in decisions.items()}
    return dict(frames=len(rows),duration_ms=times[-1]-times[0],searched=searched,stats=stats,
                p95_ms=round(float(np.percentile(latency,95))/1000,2))


def describe(tag, clip):
    group,key = tag.split('-',1)
    if group=='midas':
        return 'Midas · 远景烟雾','开发片段，标注起点有多种可能。'
    if group=='video':
        number = key[-2:]
        if key.startswith('neg'):
            return '无烟对照 '+number,'整段标记为无烟。时间从录像开始计算。'
        return '烟雾录像 '+number,'只有整段标签，缺少首烟时刻与位置。'
    number = key[7:9]
    if group=='prior':
        note = '时间覆盖完整。' if clip['full_minute'] else '未完整覆盖首次标注后的一分钟。'
        return '首烟片段 '+number,note
    if key.endswith('label'):
        return '可见烟雾 '+number,'开始时已有标注，无法推断初次出现时间。'
    return '未标注片段 '+number,'未标注画面不能作为无烟对照。'


def original(paths,group,key,clip,rows,out):
    if group=='video':
        folder = out/'frames'
        private(folder)
        for row,(i,t,image,h) in zip(rows,replay.sample(paths[group],key),strict=True):
            check((i,t,h)==(row['i'],row['t_ms'],row['sha']),'Video pixels changed')
            path = folder/(h+'.png')
            if not path.exists():
                ok,encoded = cv2.imencode('.png',image)
                check(ok,'Image unavailable')
                with path.open('xb') as f:
                    f.write(encoded)
            check(not path.is_symlink() and np.array_equal(image,cv2.imread(str(path))),'Changed preview')
            yield path,'录像时间',[[]]
    else:
        for f in clip['frames']:
            photo(paths[group],f['file'],f['sha256'])
            yield paths[group]/f['file'],f['stamp'],[[b['box'] for b in group_marks] for group_marks in f['labels']]


def display(paths,group,key,clip,rows,results,out):
    title,note = describe(group+'-'+key,clip)
    frames = []
    for row,res,(path,stamp,labels) in zip(rows,results,original(paths,group,key,clip,rows,out),strict=True):
        d = row['decision']
        pick = d.get('long',{})
        reason = res['results'].get('long') or ('repeated' if res['results'].get('repeated') else
                 d.get('skipped') or d.get('reset') or pick.get('state'))
        if reason=='source':
            reason='warming'
        frames.append(dict(src=Path(os.path.relpath(path,out)).as_posix(),stamp=stamp,labels=labels,
                           i=row['i'],t_ms=row['t_ms'],prior=pick.get('reference_ms'),raw=pick.get('box'),
                           checked=pick['box'] if reason=='accepted' else None,reason=REASONS[reason]))
    return dict(title=title,description=note,onset=group in ('midas','prior'),delta=clip.get('delta',0),frames=frames)


def render(items):
    template = Path(__file__).with_name('fire_growth_view.html').read_text()
    check(template.count('__DATA__')==1,'Viewer template changed')
    raw = json.dumps(dict(clips=items),ensure_ascii=False,separators=(',',':'),allow_nan=False)
    return template.replace('__DATA__',raw.replace('<',r'\u003c'))


def report(paths,base,confirmed,pin,out):
    private(out)
    original,plan = review.sealed(base,review.REPLAY)
    proof,rule = review.sealed(confirmed,pin)
    check(rule['first']==review.REPLAY and rule['rule']==review.RULE and
          rule['code']==digest(Path(review.__file__).read_bytes()) and
          set(proof['packets'])==set(original['packets'])=={g+'-'+k for g,k in plan['jobs']},
          'Unexpected comparison')
    data,items = {},[]
    for group,key in plan['jobs']:
        tag = group+'-'+key
        clip = replay.clips(paths[group],group)[key] if group!='video' else {}
        rows = review.read_packet(base,original,tag)
        results = review.read_packet(confirmed,proof,tag)
        data[tag] = compare(rows,results,clip.get('frames'),clip.get('delta',0))
        if group!='extra':
            items.append(display(paths,group,key,clip,rows,results,out))
    html = render(items)
    publish(out/'report.json',dict(sources=[review.REPLAY,pin],record=data,
            code=digest(Path(__file__).read_bytes()),viewer=digest(html.encode()),**OFFLINE))
    page = out/'远景烟雾复核.html'
    if not page.exists():
        with page.open('x') as f:
            f.write(html)
    check(page.read_text()==html,'Changed offline page')
    print('records',len(data),'viewer',len(items),'report',digest((out/'report.json').read_bytes()))


if __name__=='__main__':
    a,b,c,d,base,confirmed,pin,out = sys.argv[1:]
    report(replay.directories(*map(Path,(a,b,c,d))),Path(base),Path(confirmed),pin,Path(out))
