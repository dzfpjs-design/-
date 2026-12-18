"""Which first-minute plumes did every frozen policy miss? Local diagnostics only."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
from urllib.parse import unquote

import cv2

from scripts import fire_dense_audit as dense, fire_feature_gallery as gallery
from scripts import fire_dense_gallery, fire_common_view
from scripts import fire_lens_results as lens, fire_sensitive as sensitive
from scripts.fire_onset_rank import iou

SEAL = '68e8ea0efa072b3037c33e4fe567a1087f4fc545e18f6e5587081f89603dc358'
PARTS = ('timeline','fresh','extra')
POLICIES = ('base','sensitive','paired','verified','temporal','dense')
HIT, NEAR, OFF, NONE = 'hit','overlap','elsewhere','silent'


def state(box, truth):
    if not truth or not all(gallery.valid(b) for b in truth):
        raise ValueError('Missing or invalid annotation')
    if box is None:
        return NONE
    if not gallery.valid(box):
        raise ValueError('Malformed detection')
    v = max(iou(box, t) for t in truth)
    return HIT if v>=.5 else NEAR if v>0 else OFF


def classify(rows, names):
    issues = {state(r['signals'][k],r['truth']) for k in names for r in rows}
    if not issues:
        raise ValueError('Empty comparison')
    return next(t for t in (HIT,NEAR,OFF,NONE) if t in issues)


def align(row, previous, high, center, threshold):
    if (any(previous[k]!=row[k] for k in ('key','group','stamp','seconds','truth','base'))
            or row['key']!=high['key']):
        raise ValueError('Exposure or ground truth drift')
    if high['score']>=.5 and high['box'] is None:
        raise ValueError('Missing high sensitivity box')
    return dict(base=row['base'],sensitive=high['box'] if high['score']>=.5 else None,
                paired=previous['paired'],verified=previous['verified'],
                temporal=row['base'] or row['temporal'],
                dense=row['base'] or dense.candidate(center,row,threshold))


def summarize(rows):
    groups = defaultdict(list)
    used = set()
    for r in rows:
        if r['key'] in used or set(r['signals'])!=set(POLICIES):
            raise ValueError('Duplicated or incomplete results')
        used.add(r['key'])
        groups[r['group']].append(r)
    def stats(names,strict=False):
        return dict(Counter(classify(v,names) if v else 'no_earlier_label'
                   for items in groups.values()
                   for v in [[r for r in items if not strict or r['seconds']<60]]))
    info = []
    for name,seq in sorted(groups.items()):
        if (len({r['stamp']-r['seconds'] for r in seq})!=1
                or len({r['stamp'] for r in seq})!=len(seq)
                or not all(0<=r['seconds']<=60 for r in seq)):
            raise ValueError('Mixed or repeated onset')
        by_model = {k:classify(seq,[k]) for k in POLICIES}
        info.append(dict(group=name,state=classify(seq,POLICIES),by_model=by_model,
                         frames=sorted(seq,key=lambda r:r['seconds'])))
    return dict(groups=info,frames=len(rows),counts=stats(POLICIES),strict=stats(POLICIES,True),
                models={k:stats([k]) for k in POLICIES})


def run(root):
    path = root/sensitive.HOME
    def read(p,h):
        return json.loads(dense.maps.checked(p,h))
    summary = read(path/'summary.json',SEAL)
    saved = read(root/'季节值守/对照汇总.json',fire_dense_gallery.PROOF)
    records, photos = gallery.verified_rows(root,root/'时序特征定位/audit.json')
    history = lens.review(root,root/'原始候选核查')
    rows = []
    for part in PARTS:
        rel = '烟羽中心/'+part+'.json'
        center = read(root/'季节值守'/rel,saved['sources'][rel])['rows']
        key = part+'.json'
        high = read(path/key,summary['ledgers'][key])['rows']
        data = [r for r in records if r['part']==part]
        for r,a,b,c in zip(data,history[part],high,center,strict=True):
            signals = align(r,a,b,c,saved['dense_threshold'])
            if not r['truth'] or not 0<=r['seconds']<=60:
                continue
            shot = gallery.shot(r,photos)
            src = shot['src']
            prev = shot['refs'][0] if shot['refs'] else None
            def dims(url):
                photo = cv2.imread(str(root / unquote(url[3:])),cv2.IMREAD_GRAYSCALE)
                if photo is None:
                    raise ValueError('Undecodable image')
                return list(photo.shape[::-1])
            size = dims(src)
            if prev and size!=dims(prev['src']):
                raise ValueError('Mismatched history dimensions')
            rows.append(dict(group=r['group'],key=r['key'],seconds=r['seconds'],stamp=r['stamp'],
                             truth=r['truth'],signals=signals,weak=r['weak'],src=src,previous=prev,size=size))
    return summarize(rows)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    data = run(root)
    print(json.dumps({k:v for k,v in data.items() if k!='groups'}))
    print(dense.maps.seal(root/sensitive.HOME/'first-minute.json',data))
    fire_common_view.publish(root/sensitive.HOME,data)
