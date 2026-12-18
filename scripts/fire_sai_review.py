"""Private, read-only image comparison. Open locally alongside the verified images directory."""
from argparse import ArgumentParser
import json
from pathlib import Path

from scripts.fire_sai_results import open_predictions, truth_for, breakdown
from scripts.fire_sai_source import encode, require, sha, store
from scripts.fire_sai_score import _iou
from scripts.fire_sai_overlap import RED_OVERLAY


def review(root,pin,destination):
    expected=json.loads((root/'results.json').read_bytes())
    require(expected['predictions']==pin,'Unexpected result')
    batch,rows=open_predictions(root,pin)
    truth=truth_for(root,batch)
    require(expected['truth']==sha(encode(truth)) and expected['result']==breakdown(rows,truth),
            'Review and results differ')
    cards=[]
    for r in rows:
        boxes=truth[r['sha']]
        sample=dict(image=r['sha'],boxes=boxes,overlay=r['sha']==RED_OVERLAY)
        for name in ('alarm','primary','secondary','candidate'):
            active=r['alarm'] if name=='alarm' else r[name]>=.5
            box=r['base'] if name=='alarm' else r[name+'_box']
            matched=max((_iou(box,b) for b in boxes),default=0) if box and active else 0
            group=('hit' if matched>=.1 else 'other' if active else 'miss') if boxes else (
                'extra' if active else 'quiet')
            sample[name]=dict(group=group,box=box if active else None)
        cards.append(sample)
    template=Path(__file__).with_name('fire_sai_review.html').read_text()
    data=encode(cards).decode()
    require('<' not in data and template.count('__DATA__')==1,'Invalid review data')
    store(root/destination,template.replace('__DATA__',data).encode(),mutable=True)


if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('pin')
    args=parser.parse_args()
    review(args.root,args.pin,'科尔多瓦烟雾识别复核.html')
