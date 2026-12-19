"""Read masks only after the predictions are fixed. Image counts, never event times."""
from io import BytesIO
import json
from pathlib import Path
from statistics import median
import sys

import numpy as np
from PIL import Image

from scripts import fire_aus_source as aus, fire_aus_replay as trial
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

HEADS = ('primary', 'secondary', 'third')
SCORES = 'f216102b300369615d2868b1beb638b1999b405de113190d3ff3ceed501abdf0'


def selections(scores):
    views = scores['views']
    require(len(views) == len(trial.VIEWS), 'Expected full and four views')
    out = {}
    for name, block in [('full', views[:1]), ('corners', views[1:])]:
        require(scores[name] == trial.ballot(block), 'Joint decision differs')
        out[name] = scores[name]
        for i, key in enumerate(HEADS):
            p, box = max((v[i] for v in block), key=lambda pair: pair[0])
            out[name+'_'+key] = box if p >= trial.THRESHOLD else None
    return out


def compare(mask, box):
    if box is None:
        return dict(proposed=False, centered=False, contact=False, fraction=0.)
    h, w = mask.shape
    a, b, u, v = box
    require(0 <= a < u <= 1 and 0 <= b < v <= 1, 'Outside canvas')
    x, y = int((a+u)*w/2), int((b+v)*h/2)
    patch = mask[int(b*h):int(np.ceil(v*h)), int(a*w):int(np.ceil(u*w))]
    return dict(proposed=True, centered=bool(mask[y,x]), contact=bool(patch.any()),
                fraction=round(float(patch.mean()), 6))


def evaluate(root, pin):
    out = root/aus.HOME/'replay'
    index = json.loads(checked(out/'scores.json', pin))
    ledger = json.loads(checked(out/'views.json', index['input']))
    require(ledger['protocol'] == seal(out/'method.json',trial.method()), 'Unpinned method')
    rows = []
    files = dict(index['files'])
    for ref, (row, _), (identity, raw) in zip(ledger['items'],aus.images(root,trial.SOURCE),
                                              aus.masks(root,trial.SOURCE),strict=True):
        sha = ref['sha']
        require(row['sha256']==sha and identity==row['id'], 'Misaligned image')
        scores = json.loads(checked(out/sha/'scores.json', files.pop(sha)))
        require(scores['protocol']==ledger['protocol'] and scores['sha']==sha
                and scores['input']==index['input'], 'Foreign scores')
        decisions = selections(scores)
        with Image.open(BytesIO(raw)) as layer:
            require(layer.mode=='L' and layer.size==trial.FULL[2:], 'Wrong mask')
            pixels = np.asarray(layer)
            require(np.isin(pixels, [0,255]).all() and pixels.any(), 'Missing smoke reference')
            mask = pixels==255
        rows.append(dict(id=identity, group=row['group'], cohort=row['cohort'],
                         fraction=round(float(mask.mean()),8), ms=scores['ms'],
                         checks={k:compare(mask,v) for k,v in decisions.items()}))
    require(not files and len(rows)==70, 'Wrong corpus')
    groups = {}
    for group in ['main', 'supplement', *sorted({r['group'] for r in rows})]:
        part = [r for r in rows if group in (r['group'], r['cohort'])]
        data = {}
        for key in rows[0]['checks']:
            data[key] = {k:sum(r['checks'][key][k] for r in part)
                         for k in ('proposed','centered','contact')}
        groups[group] = dict(count=len(part), median_area=median(r['fraction'] for r in part), counts=data)
    return dict(source=trial.SOURCE, scores=pin, script=digest(Path(__file__).read_bytes()), rows=rows,
                groups=groups, median_full_ms=median(r['ms'][0] for r in rows),
                median_corners_ms=median(sum(r['ms'][1:]) for r in rows))


if __name__ == '__main__':
    folder = Path(sys.argv[1])
    report = evaluate(folder,sys.argv[2] if len(sys.argv)>2 else SCORES)
    print('report', seal(folder/aus.HOME/'replay'/'report.json', report))
    for name, result in report['groups'].items():
        print(name, result['count'], ' '.join(f"{v['centered']}/{v['proposed']}"
              for v in result['counts'].values()))
    print('median ms',report['median_full_ms'],report['median_corners_ms'])
