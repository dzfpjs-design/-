"""Make a private, read-only contact sheet from verified development images."""
import json
import os
from pathlib import Path
import re
import sys

from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, verified_json
from scripts.fire_short_score import ARMS, IMAGES, INDEX, TRUTH
from scripts.fire_stream_gaps import iou

COMPARISON = '5ddd1cfa478c55604f7f5fffa235c8c34db0c43324404422d03e6a9a4e0a8c4e'
PAGE = '首烟时效核对.html'


def early_regions(sample, arm):
    """Only explain an earlier indication. Never revise its score or the human clock."""
    left = sample['meta']['left']
    early = [f for f in sample['frames'] if f['t']<=left and f['methods'][arm]['hit']]
    later = next((f for f in sample['frames'] if f['t']>left and f['refs']), None)
    same = next((f for f in early if any(iou(f['methods'][arm]['box'],r)>=.5 for r in f['refs'])),None)
    if same:
        return dict(kind='same',time=same['t'],reference=same['t'])
    if later:
        match = next((f for f in early if any(iou(f['methods'][arm]['box'],r)>=.5 for r in later['refs'])),None)
        if match:
            return dict(kind='later',time=match['t'],reference=later['t'])
    if early:
        return dict(kind='different' if later else 'unknown',time=early[0]['t'],reference=None)
    return None


def render(records):
    text = json.dumps(records,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    return Path(__file__).with_suffix('.html').read_text().replace(
        '/*PANELS*/',text.replace('<',r'\u003c'))


def read(folder):
    data = verified_json(folder/'paired.json',COMPARISON)
    check(data['truth']==TRUTH and data['run']==INDEX and
          all(data[k] is False for k in ['training','field_evidence','acceptance']), 'Invalid scope')
    photos = verified_json(folder/'images.json',IMAGES)['entries']
    pool = {v['file']:v['sha256'] for v in photos.values()}
    root = folder.resolve()/'frames'
    check(not root.is_symlink(), 'Invalid source directory')
    records = sorted(data['panels'].values(),key=lambda p:(p['meta']['camera'],p['meta']['times'][0]))
    for sample in records:
        if sample['meta']['kind']=='primary':
            sample['early'] = {a:early_regions(sample,a) for a in ARMS}
        for f in sample['frames']:
            name = f['file']
            check(re.fullmatch('[0-9a-f]{64}[.]jpg',name) and (root/name).resolve()==root/name
                  and digest((root/name).read_bytes())==pool.pop(name,None), 'Changed photograph')
    check(not pool and len(records)==167,'Incomplete panels')
    return records


def build(folder):
    html = render(read(folder))
    target = folder/PAGE
    if target.exists():
        check(not target.is_symlink() and html==target.read_text(), 'Review has changed')
    else:
        temp = target.with_suffix('.tmp-'+str(os.getpid()))
        with temp.open('x') as stream:
            stream.write(html)
        temp.chmod(0o400)
        try:
            os.link(temp,target)
        finally:
            temp.unlink()
    return digest(target.read_bytes())


if __name__=='__main__':
    os.umask(0o077)
    print(build(Path(sys.argv[1])))
