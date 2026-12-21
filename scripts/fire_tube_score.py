"""Open the reference and controls only after the temporal predictions have been committed."""
import os
from pathlib import Path
import sys

from scripts import fire_short_review as archive, fire_short_score as short, fire_tube_replay as vit
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

INDEX = '9936d47dd430fa24255bf5a045d0a399e438196947ae898ab9d0a4ec10e9d0f9'
PLAN = 'f8f473ea3370079589d728d52835a4a7b2f0f8a2ea6001fcf5d8719f2a6bea82'
POLICIES = ('yolo11s','peak_window','all_window','all_fresh','two_images')
REFERENCE = ('yolo11n','yolov8s','temporal')


def decision(box):
    return dict(hit=bool(box),box=box)


def votes(boxes, temporal):
    simple = decision(boxes['peak'] if boxes['score']>=.5 else None)
    outputs = dict(yolo11s=simple)
    for mode in ('peak','all'):
        # The temporal model can respond to a plume in an older image. In that
        # case its window response counts, but it supplies no current location.
        tracks = temporal[mode]
        outputs[mode+'_window'] = dict(hit=bool(tracks),box=tracks[0]['current'] if tracks else None)
    active = [hit for hit in temporal['all'] if hit['current']]
    outputs['all_fresh'] = decision(active[0]['current'] if active else None)
    outputs['two_images'] = decision(next((h['current'] for h in active if h['distinct']>=2),None))
    return outputs


def paired(root, short_dir, long_dir):
    dest = root/'temporal'
    spec = verified_json(dest/'plan.json',PLAN)
    check(spec['script']==vit.detector.dict_digest(Path(vit.__file__)) and spec['boxes']==vit.BOXES
          and spec['history']==vit.WINDOW, 'Changed temporal code')
    inputs, locations = vit.verified(root)
    idx = verified_json(dest/'index.json',INDEX)
    check(idx['plan']==PLAN and idx['views'].keys()==inputs.keys(),'Incomplete inference')
    reference = verified_json(short_dir/'paired.json',archive.COMPARISON)['panels']
    source = verified_json(long_dir/'comparison.json',vit.detector.LEGACY)
    controls = {r['key']:r for r in source['records'] if r['retained'] and r['role']=='no_smoke'
                and r['split']!='test'}
    check(set(inputs)==set(reference)|set(controls) and not set(reference)&set(controls),
          'Incorrect comparison population')
    for key,view in inputs.items():
        data = verified_json(dest/(key+'.json'),idx['views'][key])
        packet = data['value']
        check(data['digest']==digest(vit.detector.bench.encode(packet)) and packet['run']==PLAN
              and packet['key']==key and locations[key]['key']==key, 'Prediction identity changed')
        panel = reference.get(key)
        stamps = [x['t'] for x in view['frames']]
        if panel:
            frames = panel['frames']
            check(view['slot']==0 and stamps==[f['t']-frames[0]['t'] for f in frames],
                  'Changed original clock')
        else:
            check(view['slot']==1 and key in controls, 'Control mismatch')
            frames = [dict(t=t,methods={}) for t in stamps]
        for raw,f,b,t in zip(view['frames'],frames,locations[key]['rows'],packet['rows'],strict=True):
            check(b['t']==t['t']==raw['t'] and b['sha']==raw['sha']
                  and (not panel or raw['file']==f['file']),'Wrong exposure')
            vit.detector.read(short_dir if panel else long_dir,raw)
            f['methods'].update(votes(b,t))
            f['candidates'] = len(b['boxes'])
        yield key,panel,frames,controls.get(key)


def summarize(group):
    names = ('early','in_window','paired','paired_aligned','any_aligned','by_L_10','by_L_30')
    return dict(count=len(group), methods={m:{name:sum(r[m][name] for r in group) for name in names}
                for m in (*REFERENCE,*POLICIES)})


def compare(root, short_dir, long_dir):
    primary, nuisance, disputed, multi = {},{}, {},0
    for key,panel,frames,control in paired(root,short_dir,long_dir):
        multi += sum(f['candidates']>1 for f in frames)
        if control:
            neg = {m:short.score.negative([f['t'] for f in frames],
                                         [f['methods'][m]['hit'] for f in frames]) for m in POLICIES}
            neg.update({m:control['methods'][m] for m in REFERENCE})
            check(len({(item['exposure_s'],item['paired_s'],item['evaluated']) for item in neg.values()})==1,
                  'Unpaired control exposure')
            nuisance[key] = neg
        elif panel['meta']['kind']=='primary':
            meta = panel['meta']
            isolated = not any(panel[k] for k in ('prior','prior_day','prior_pixels','shared_day','duplicate'))
            results = {m:short.episode(frames,m,meta['left'],meta['right']) for m in (*REFERENCE,*POLICIES)}
            for m in REFERENCE:
                check(results[m]==panel['results']['methods'][m], 'Existing baseline moved')
            primary[key] = dict(isolated=isolated,split=meta['split'],methods=results)
        else:
            check(panel['meta']['kind']=='no_visible_smoke','Invalid quarantine')
            disputed[key] = {m:sum(f['methods'][m]['hit'] for f in frames) for m in (*REFERENCE,*POLICIES)}
    check((len(primary),len(nuisance),len(disputed))==(75,10,92),'Unpaired set')
    stats = {}
    for key,predicate in [('all',lambda r:True),('isolated',lambda r:r['isolated']),
                          ('train',lambda r:r['split']=='train'),('val',lambda r:r['split']=='val')]:
        stats[key] = summarize([r['methods'] for r in primary.values() if predicate(r)])
    for m in (*REFERENCE,*POLICIES):
        totals = stats['all']['methods'][m]
        totals.update(controls=sum(bool(r[m]['episodes']) for r in nuisance.values()),
                      episodes=sum(len(r[m]['episodes']) for r in nuisance.values()),
                      paired_seconds=sum(r[m]['paired_s'] for r in nuisance.values()),
                      triggers=sum(len(r[m]['triggers']) for r in nuisance.values()),
                      disputed=sum(v[m] for v in disputed.values()))
    return dict(index=INDEX,source=archive.COMPARISON,control_source=vit.detector.LEGACY,
                stats=stats,primary=primary,nuisance=nuisance,disputed=disputed,multiple=multi,
                acceptance=False,field_evidence=False,training=False)


if __name__=='__main__':
    os.umask(0o077)
    destination,opened,history = map(Path,sys.argv[1:])
    result = compare(destination,opened,history)
    target = destination/'comparison.json'
    publish(target,result)
    print(digest(target.read_bytes()))
