"""Identify size, placement and threshold errors without changing inference or labels."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from scripts import fire_dense_audit as audit, fire_feature_gallery as gallery
from scripts.fire_onset_rank import iou

PROOF = '64c21288a6dfa1d5c7130c9eea0e4442e5c3af1171a8f807c9934b5fae462de5'


def diagnose(rows):
    """Per-frame and per-view diagnostics. No truth data is used to select a prediction."""
    groups = defaultdict(list)
    for row in rows:
        if not row['truth'] or not 0 <= row['seconds'] <= 60:
            continue
        def count(tag):
            groups[tag].append(row['group'])
        count('total')
        box = row['best']
        if not box:
            continue
        x,y = (box[0]+box[2])/2,(box[1]+box[3])/2
        def resize(truth):
            w,h = (truth[2]-truth[0])/2,(truth[3]-truth[1])/2
            return x-w,y-h,x+w,y+h
        def recenter(truth):
            cx,cy = (truth[0]+truth[2])/2,(truth[1]+truth[3])/2
            w,h = (box[2]-box[0])/2,(box[3]-box[1])/2
            return cx-w,cy-h,cx+w,cy+h
        truth = row['truth']
        count('candidate')
        if any(t[0] <= x <= t[2] and t[1] <= y <= t[3] for t in truth):
            count('center_inside')
        if any(iou(box,t) >= .5 for t in truth):
            count('unthresholded')
        if any(iou(resize(t),t) >= .5 for t in truth):
            count('hypothetical_known_extent')
        if any(iou(recenter(t),t) >= .5 for t in truth):
            count('hypothetical_known_center')
    return {name:(len(ids),len(set(ids))) for name,ids in groups.items()}


def compare(root):
    home = root/'季节值守'
    saved = json.loads(audit.maps.checked(home/'对照汇总.json',PROOF))
    rows, images = gallery.verified_rows(root,root/'时序特征定位/audit.json')
    for part in audit.field.OLD:
        name = f'烟羽中心/{part}.json'
        predictions = json.loads(audit.maps.checked(home/name,saved['sources'][name]))['rows']
        source = [r for r in rows if r['part']==part]
        for r,pred in zip(source,predictions,strict=True):
            r['temporal'] = audit.candidate(pred,r,saved['dense_threshold'])
            r['best'] = (pred['prediction'] or {}).get('box')
    data = gallery.assemble(rows,images)
    stats = saved['historical']['dense']
    if (len(data['groups'])!=stats['early_views'] or data['total']!=stats['daily_hints'] or
            sum(g['state'] in ('base','gain') for g in data['groups'])!=stats['early_hits']):
        raise ValueError('Saved results and view disagree')
    return data, diagnose(rows)


def build(root):
    root = root.resolve()
    home = (root/'季节值守').resolve()
    if not home.is_relative_to(root):
        raise ValueError('Unexpected destination')
    data, diagnostic = compare(root)
    page = gallery.render(data).replace('烟羽变化核对','首分钟烟羽中心核对')
    target = home/'首分钟烟羽中心核对.html'
    with NamedTemporaryFile(dir=home, mode='w', encoding='utf-8', delete=False) as fp:
        fp.write(page)
    os.replace(fp.name,target)
    return diagnostic


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    print(build(parser.parse_args().root))
