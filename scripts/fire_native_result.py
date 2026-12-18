"""Score only locked native-window predictions. Keep all existing alerts ahead of new locations."""
import argparse
from collections import Counter
from pathlib import Path
import os

from scripts import fire_native_compare as evaluation, fire_auxiliary_score as existing
from scripts.fire_crop_localization import episodes
from scripts.fire_onset import read,require,fingerprint

PROTOCOL='63377a0ce48a6394eace570a401d8943ac51b50e4db75ee5fb0fa7178f47b47d'
INPUTS='8fe05bf0d2908bc3931dc4b40b77d464965a51359627ba7630bb7813954e9657'
OUTPUTS='256768ed8e65c20b01d641677493d31dce1d2493ee21c156be204133ae3d2fb3'


def assess(events,controls,get):
    fire=[dict(r,cue=get(r)) for r in events]
    daily=[dict(r,reported=r['base'] or get(r)) for r in controls]
    result=existing.measure(fire,'combined')
    result.update(frames_to_review=sum(bool(s['reported']) for s in daily),episodes=len(episodes(daily)))
    return result


def locked(root):
    camera=evaluation.camera
    folder=root/camera.HOME
    config=read(folder/'protocol.json',PROTOCOL)
    require(config['weights']==evaluation.WEIGHTS and
            config['code']==fingerprint(Path(evaluation.__file__).read_bytes()),'Different operating points')
    source=read(folder/'inputs.json',INPUTS)
    records=read(folder/'outputs.json',OUTPUTS)
    require(records['protocol']==PROTOCOL,'Wrong scoring method')
    images={}
    windows={}
    for part in (*camera.EVENTS,*camera.DAYS):
        batch=read(folder/part/'scores.json',records['files'][part])
        require(batch['protocol']==PROTOCOL and batch['source']==source[part],'Mixed predictions')
        for (m,_),s in zip(camera.loaded(root,part,source[part],False),batch['rows'],strict=True):
            require(m['key']==s['key'] and s['key'] not in images and m['status']==s['status'],'Bad replay')
            images[s['key']]=s
            windows[s['key']]=m
    return images,config['limits'],windows


def coverage(early,windows):
    hits=Counter()
    for r in early:
        entry=windows[r['key']]
        kinds={box['method'] for box in entry['regions'] for t in r['truth']
               if evaluation.fit.coordinates(box['rect'],t) is not None}
        hits['+'.join(sorted(kinds)) if kinds else entry['status']]+=1
    return dict(hits)


def run(root):
    images,limits,windows=locked(root)
    events,days=existing.join(root)
    require(set(images)=={r['key'] for r in events+days},'Partial source')
    early=[r for r in events if r['truth'] and 0<=r['t']<=60]
    result=dict(base=assess(events,days,lambda r:None),auxiliary=assess(events,days,lambda r:r['cue']))
    for branch,rules in limits.items():
        for label,level in rules.items():
            def get(r):
                return evaluation.decision(images[r['key']]['scores'],branch,level)
            key=branch+'_'+label
            result[key]=assess(events,days,get)
            result['combined_'+key]=assess(events,days,lambda r:r['cue'] or get(r))
    for k,x in result.items():
        print(k,len(x['early']),x['strict'],len(x['first']),x['correct'],x['prior'],x['frames_to_review'],x['episodes'])
    counts=[dict(Counter(images[r['key']]['status'] for r in rows)) for rows in (early,events,days)]
    print(counts,coverage(early,windows))
    return evaluation.camera.clips.maps.seal(root/evaluation.camera.HOME/'report.json',
        dict(outputs=OUTPUTS,source=existing.FRAMES,code=fingerprint(Path(__file__).read_bytes()),items=result,
             readiness=counts,coverage=coverage(early,windows)))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    os.umask(0o077)
    print(run(parser.parse_args().root.resolve()))
