"""Build a read-only, local side-by-side review from already frozen predictions."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_auxiliary_score import join
from scripts.fire_onset import read,require,fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_feature_maps import store

ASSESSMENT = '8a707133c1a389df98646ca2693d26cf42d33c0a4418f8354d6d96b255142786'
NATIVE = 'e9ccaa1b5c199ab0ae57dab0ce51e13c42a12e705079912d760995614d6abfa0'


def cases(root,folder,*,native=False):
    report = read(folder/'assessment.json',NATIVE if native else ASSESSMENT)
    predictions = read(folder/'predictions.json',report['predictions'])['predictions']
    events,controls = join(root)
    require(set(predictions)=={r['key'] for r in events+controls},'Changed review set')
    checked = {}
    def url(row):
        key = row['key']
        if key not in checked:
            path = (root/row['file']).resolve()
            require(path.is_relative_to(root) and fingerprint(path.read_bytes())==key,'Unverified original')
            checked[key] = quote(os.path.relpath(path,folder))
        return checked[key]
    seen = {}
    output = []
    for row in sorted(events+controls,key=lambda r:(r['part'],r['group'],r['stamp'])):
        source = row['part'],row['group']
        previous = seen.get(source)
        seen[source] = row
        truth = row.get('truth',[])
        base = row['base']
        trial = predictions[row['key']][report['primary']]
        alert = base or trial
        if truth and 0<=row['t']<=60:
            category = 'hit' if any(iou(alert,b)>=.5 for b in truth) else 'offset' if alert else 'miss'
        elif not base and trial and 't' not in row:
            category = 'control'
        elif not base and trial and row.get('kind')=='pre_onset':
            category = 'before'
        else:
            continue
        lag = row['stamp']-previous['stamp'] if previous else None
        pair = previous if lag and 0<lag<=150 else None
        when = datetime.fromtimestamp(row['stamp'],ZoneInfo('America/Los_Angeles'))
        output.append(dict(kind=category,view=row['group'].rsplit('_',1)[-1],
                           date=when.strftime('%Y-%m-%d %H:%M:%S'),offset=row.get('t'),
                           current=url(row),past=url(pair) if pair else None,lag=lag if pair else None,
                           boxes=truth,signal=alert,base=bool(base)))
    require(len([r for r in output if r['boxes']])==report['metrics']['denominators']['early_frames'],
            'Review missing labeled observations')
    require(sum(r['kind']=='control' for r in output)==report['metrics']['combined'][report['primary']]['added_frames'],
            'Review missing additional controls')
    return output


def publish(root,folder,*,native=False):
    template = Path(__file__).with_suffix('.html').read_text()
    title = '首分钟烟羽复查'
    if native:
        title = '原图微烟复查'
        template = template.replace('首分钟烟羽复查',title).replace('联合方案补充提示','原图模型补充提示')
    payload = json.dumps(cases(root,folder,native=native),ensure_ascii=False,allow_nan=False).replace('<',r'\u003c')
    require(template.count('__FROZEN_CASES__')==1,'Review template changed')
    return store(folder/(title+'.html'),template.replace('__FROZEN_CASES__',payload).encode())


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--native',action='store_true')
    args=parser.parse_args()
    print(publish(args.root.resolve(),args.folder.resolve(),native=args.native))
