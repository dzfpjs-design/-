"""Read-only private visual comparison. Keep both interpretations and camera clocks separate."""
import argparse
import json
from pathlib import Path
import os
from scripts import fire_canopy_movies as trial
from scripts.fire_onset import read, require, fingerprint

REPORT='143f8c0713050b4c053d5cbec42cd129c3c8aa8cbd5712909ecdc1d68c44d69d'
ALTERNATE='4fe23d3b500243833575f3bf2a097b47589aaf842a5f8918e5a8b793e71f385c'


def pixels(box):
    return [a*n for a,n in zip(box,[640,360,640,360],strict=True)] if box else None


def compare(folder):
    result=read(folder/'comparison.json',REPORT)
    reference=read(folder/'second-read.json',ALTERNATE)
    source=read(folder/'alert-source.json',trial.SOURCE)
    plan=read(folder/'protocol.json',result['plan'])
    models={k:read(folder/(k+'.json'),sha)['rows'] for k,sha in result['files'].items()}
    groups={}
    for i,r in enumerate(read(folder/'inputs.json',plan['inputs'])):
        name=r['group']
        spec=source['events'][name]
        second=reference[name]
        entry=groups.setdefault(name,dict(day=spec['day'],camera=spec['camera'],first=spec['first_candidate'],
             alternate=second['suspected']['frame'],clear=second['clear']['frame'],images=[]))
        a=entry['images']
        primary=spec['frames'][len(a)]
        record=result['scenes'][name]['rows'][len(a)]
        raw=trial.clips.maps.checked(folder/r['file'],r['digest'])
        require(fingerprint(raw)==primary['digest'] and record['frame']==primary['frame']==r['frame']
                and primary['pose']=='prior','Wrong picture')
        base=models['detector'][i]
        temporal=models['temporal'][i]
        require(r['digest']==base['key']==temporal['key'],'Mixed sources')
        joint=temporal['decisions'].get('joint',{})
        boxes={'base':pixels(base['base']),'focus':pixels(base['base'] or base['extra']),
               'joint':pixels(base['base'] or (joint.get('adjusted') if joint.get('send') else None))}
        for m in ('raccoon','quokka'):
            hit=models[m][i]
            require(hit['digest']==r['digest'],'Mixed detector output')
            for mode in ('fixed','weak'):
                key=m+'_'+mode
                boxes[key]=pixels(hit['boxes'][0][1]) if key in record['triggered'] else None
        note=next((second[k] for k in ('suspected','clear') if second[k]['frame']==r['frame']),None)
        a.append(dict(frame=r['frame'],file=r['file'],clock=primary['clock'],delta=record['delta'],boxes=boxes,
                     area=spec['areas'][record['area']]['xyxy'] if 'area' in record else None,
                     other=note['box'] if note else None,transcription=note['display_hms'] if note else None))
    return groups


def save(root):
    folder=root/trial.HOME
    data=json.dumps(compare(folder),ensure_ascii=False,allow_nan=False).replace('<',r'\u003c')
    html=Path(__file__).with_suffix('.html').read_text().replace('__FRAMES__',data)
    return trial.clips.maps.store(folder/'首烟对比.html',html.encode())


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    os.umask(0o077)
    print(save(parser.parse_args().root.resolve()))
