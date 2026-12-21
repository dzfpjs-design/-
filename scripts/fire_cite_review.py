"""Review complete paired timing decisions against local originals, without publishing images."""
import json
import os
from pathlib import Path
import re
import sys

from scripts import fire_cite_score as score
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, verified_json

ARMS = ('yolo11n','yolov8s','temporal','smokeynet')


def rectangle(value):
    if value is None:
        return None
    check(len(value)==4 and all(type(t) in (int,float) for t in value)
          and 0<=value[0]<value[2]<=1 and 0<=value[1]<value[3]<=1,'Box outside source')
    return [round(t,6) for t in value]


def view(entry, labels, images, rows, threshold):
    check(entry['name']==labels['name'] and entry['human']==labels['human'],'Different human record')
    human=entry['human']
    positive=entry['role']=='onset'
    frames=[]
    for stamp,ref,p in zip(labels['frames'],images['frames'],rows,strict=True):
        t=stamp['epoch']
        name=ref['file']
        check(p['sha256']==ref['sha256'] and re.fullmatch('[0-9a-f]{64}\\.jpg',name)
              and t-labels['frames'][0]['epoch']==p['epoch'],'Wrong review image or clock')
        if positive and not (human['group_first']<=t<=human['group_last']):
            continue
        votes=score.decisions(p,threshold)
        flags=[votes[k] for k in ARMS]
        boxes=[rectangle((p[m] or {}).get('box')) if votes[m] and m!='yolov8s' else None for m in ARMS]
        frames.append(dict(t=t,file=name,flags=flags,boxes=boxes))
    check(bool(frames),'Empty review')
    matched=False
    status=[]
    if positive:
        check({human['L'],human['R']}<={f['t'] for f in frames},'Missing onset boundary')
        matched=(entry['retained'] and not entry['prior_group_in_range'] and human['interval_seconds']<=60
                 and all(v['evaluated_at_L'] and v['evaluated_at_R'] for v in entry['methods'].values()))
        for k in ARMS:
            d=entry['methods'][k]
            status.append(dict(early=d['early'],uncertain=d['ambiguous'],within=d['clean_L60'],
                               paired=d['evaluated_60'],delay=d['seconds_from_R']))
    else:
        for k in ARMS:
            d=entry['methods'][k]
            status.append(dict(episodes=d['episodes'],scored=d['evaluated'],seconds=d['paired_s']))
    return dict(name=entry['name'],camera=entry['camera'],retained=entry['retained'],matched=matched,
                left=human.get('L'),right=human.get('R'),frames=frames,status=status)


def rows(root,pin,*,geometry=None):
    report=verified_json(root/'comparison.json',pin)
    check(report['acceptance'] is False and report['field_evidence'] is False and report['run']==score.RUN,
          'Not this offline study')
    run=root/'replay'
    index=verified_json(run/'index.json',report['predictions'])
    plan=verified_json(run/'plan.json',score.RUN)
    entries,images,_=score.validate_sources(root)
    check(set(entries)==index['views'].keys()=={r['key'] for r in report['records']} and
          len(report['records'])==149 and index['run']==score.RUN,'Incomplete data')
    check(not (root/'frames').is_symlink(),'Unsafe image directory')
    output=[]
    used=set()
    for entry in report['records']:
        key=entry['key']
        seq=score.packet(run,key,images[key],score.RUN,index['views'][key])
        for f in images[key]['frames']:
            path=root/'frames'/f['file']
            check(not path.is_symlink() and digest(path.read_bytes())==f['sha256'],'Image changed after replay')
        item=view(entry,entries[key],images[key],seq,plan['recipe']['thresholds'][1])
        if geometry is not None and item['matched']:
            attach(item,geometry[key])
            used.add(key)
        output.append(item)
    check(geometry is None or used==geometry.keys(),'Incomplete spatial study')
    check(sum(len(x['frames']) for x in output)>0 and sum(x['retained'] for x in output)==137,
          'Review cohort mismatch')
    return output


def render(data):
    raw=json.dumps(data,allow_nan=False,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    template=Path(__file__).with_suffix('.html').read_text()
    check(template.count('@@RECORDS@@')==1,'Review template changed')
    return template.replace('@@RECORDS@@',raw).encode()


def spatial_evidence(folder,pin):
    from scripts.fire_cite_spatial import SUMMARY,INDEX
    from scripts.fire_cite_localize import LABELS
    info=verified_json(folder/'首烟标注/localization.json',pin)
    check(info['summary']==SUMMARY and info['prediction']==INDEX and info['annotations']==LABELS
          and info['acceptance'] is False and info['field_evidence'] is False
          and info['iou']==.5 and len(info['records'])==59,'Different study or thresholds')
    return info['records']


def attach(record,annotation):
    check(record['matched'],'Unpaired times')
    for side,stamp in [('L',record['left']),('R',record['right'])]:
        frame,=[f for f in record['frames'] if f['t']==stamp]
        data=annotation[side]
        check(data['file']==frame['file'],'Different camera instant')
        frame['ref']=rectangle(data['ref'])
        for i,method in enumerate(ARMS):
            result=data['detectors'][method]
            box=rectangle(result['box'])
            check(frame['flags'][i] is result['hit'] and (i==1 or frame['boxes'][i]==box),
                  'Model output mismatch')
            frame['boxes'][i]=box
    record['conflict']=annotation['L']['ref'] is not None
    record['reference']=annotation['R']['ref'] is not None
    return record


def build(root,pin,*,spatial=None):
    check(not root.is_symlink() and not root.stat().st_mode&0o077,'Private location required')
    geometry=spatial_evidence(root,spatial) if spatial else None
    html=render(rows(root,pin,geometry=geometry))
    path=root/('首烟位置复核.html' if spatial else '首烟逐帧复核.html')
    if path.exists():
        check(not path.is_symlink() and path.read_bytes()==html,'Existing review differs')
    else:
        with path.open('xb') as f:
            f.write(html)
    return digest(html)


if __name__=='__main__':
    os.umask(0o077)
    check(len(sys.argv) in (3,4),'Specify archive, score hash and optionally the localization hash')
    print(build(Path(sys.argv[1]),sys.argv[2],spatial=sys.argv[3] if len(sys.argv)==4 else None))
