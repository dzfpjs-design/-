"""Join fixed smoke predictions with independent label files, keeping unmarked frames separate."""
import argparse
from collections import defaultdict, Counter
from pathlib import Path
import os

from scripts import fire_canopy_stills as photos
from scripts.fire_onset import require, read, fingerprint


def references(root):
    for filename,pin in {**photos.TARGETS,'外部干扰/manifest':photos.SOURCES['外部干扰/manifest']}.items():
        for item in read(root/(filename+'.json'),pin):
            if '外部干扰' in filename:
                require(item['truth']==0 and item['origin']=='pyronear/pyro-sdis','Not a verified negative')
                yield item['sha256'],'hard',[]
            elif '同源复测' in filename:
                require(item['truth']==int(bool(item['boxes'])),'Missing validated label')
                yield item['sha256'],item['split'],item['boxes']
            else:
                # The original video collection does not certify unlabelled photos as negatives.
                yield item['digest'],'video',item['boxes'] or None


def predictions(data):
    loc={}
    for tag,entry in [('primary',data['primary']),('secondary',data['secondary'])]:
        p,box=entry
        require(0<=p<=1 and (p<.5 or box),'Bad original')
        loc[tag]=box if p>=.5 else None
    loc['base']=data['base']
    require(set(data['candidates'])==set(photos.net.MODELS),'Wrong detector set')
    for name,boxes in data['candidates'].items():
        p,box=boxes[0] if boxes else (0,None)
        loc[name]=box if p>=.5 else None
        loc[name+'_weak']=box if p>=.05 else None
        loc['with_'+name]=data['base'] or loc[name]
    return loc


def counts(inputs):
    result=defaultdict(Counter)
    for row,section,truth in inputs:
        key='unknown' if truth is None else 'positive' if truth else 'negative'
        for name,box in predictions(row).items():
            record=result[name]
            record[key]+=1
            if box:
                record[key+'_flag']+=1
                if truth and any(photos.net.overlap(box,t)>=.5 for t in truth):
                    record['located']+=1
    return dict(result)


def compare(root,pin):
    folder=root/photos.net.HOME/photos.FOLDER
    meta=read(folder/'index.json',pin)
    source=photos.records(root)
    require(photos.plan(root,source)==meta['plan'],'New settings')
    rows=[]
    for i,sha in enumerate(meta['blocks']):
        data=read(folder/f'{i:04d}.json',sha)
        require(data['plan']==meta['plan'],'Wrong model')
        rows.extend(data['rows'])
    truth={k:(part,boxes) for k,part,boxes in references(root)}
    require(len(truth)==len(source) and [r['key'] for r in rows]==[s['key'] for s in source],'Shifted label')
    inputs=[(r,*truth[r['key']]) for r in rows]
    result={'all':counts(inputs)}
    for part in sorted(set(t[1] for t in inputs)):
        result[part]=counts([t for t in inputs if t[1]==part])
    for name,x in result['all'].items():
        print(name,x['negative_flag'],x['positive_flag'],x['located'],x['unknown_flag'])
    return photos.net.clips.maps.seal(folder/'result.json',dict(source=pin,results=result,
                                               code=fingerprint(Path(__file__).read_bytes())))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('pin')
    args=parser.parse_args()
    os.umask(0o077)
    print(compare(args.root.resolve(),args.pin))
