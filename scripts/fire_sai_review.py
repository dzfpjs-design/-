"""Private, read-only image comparison. Open locally alongside the verified images directory."""
from argparse import ArgumentParser
import json
from pathlib import Path

from scripts.fire_sai_results import open_predictions, truth_for, breakdown
from scripts.fire_sai_source import encode, require, sha, store
from scripts.fire_sai_score import _iou
from scripts.fire_sai_overlap import RED_OVERLAY


def card(row, boxes):
    """Keep the operating decision separate from the inactive model's top box."""
    sample=dict(image=row['sha'],boxes=boxes,overlay=row['sha']==RED_OVERLAY)
    for name in ('alarm','primary','secondary','candidate'):
        active=row['alarm'] if name=='alarm' else row[name]>=.5
        box=row['base'] if name=='alarm' else row[name+'_box']
        overlap=max((_iou(box,b) for b in boxes),default=0) if box and active else 0
        group=('hit' if overlap>=.1 else 'other' if active else 'miss') if boxes else (
            'extra' if active else 'quiet')
        result=dict(group=group,box=box if active else None)
        if not active:
            source='primary' if name=='alarm' else name
            top=row[source+'_box']
            best=max((_iou(top,b) for b in boxes),default=None) if top else None
            result['proposal']=dict(box=top,score=row[source],iou=best,
                                    aligned=best is not None and best>=.1)
        sample[name]=result
    return sample


def review(root,pin,destination):
    expected=json.loads((root/'results.json').read_bytes())
    require(expected['predictions']==pin,'Unexpected result')
    batch,rows=open_predictions(root,pin)
    truth=truth_for(root,batch)
    require(expected['truth']==sha(encode(truth)) and expected['result']==breakdown(rows,truth),
            'Review and results differ')
    cards=[card(row,truth[row['sha']]) for row in rows]
    template=Path(__file__).with_name('fire_sai_review.html').read_text()
    data=encode(cards).decode()
    require('<' not in data and template.count('__DATA__')==1,'Invalid review data')
    store(root/destination,template.replace('__DATA__',data).encode())


if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('pin')
    args=parser.parse_args()
    review(args.root,args.pin,'烟羽低分候选复核.html')
