"""Fixed crop check on opened stills only. Never use an empty location as no-smoke truth."""
from collections import Counter
from pathlib import Path
import argparse
import os

from generic_agents import fire_cue_crop as crop
from generic_agents.smoke_detector import _decode
from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_onset import read, require, fingerprint, serialize
from scripts.fire_onset_rank import iou

DAYS = ('watch','clear')


def french(root):
    from scripts import fire_canopy_france as archive
    from scripts.fire_skyline_replay import STILLS
    photos = archive.photos
    folder = root/photos.net.HOME/photos.FOLDER
    index = read(folder/'index.json',STILLS)
    plan = read(folder/'plan.json',index['plan'])
    images = photos.records(root)
    require(plan['original']==[photos.PRIMARY,photos.SECONDARY] and plan['sources']==photos.SOURCES
            and plan['labels']==photos.TARGETS and plan['source']==fingerprint(serialize(images)),
            'Different French model or input list')
    rows = []
    for n,pin in enumerate(index['blocks']):
        batch = read(folder/f'{n:04d}.json',pin)
        require(batch['plan']==index['plan'],'Mixed model runs')
        rows.extend(batch['rows'])
    require([p['key'] for p in images]==[v['key'] for v in rows],'Wrong French photo order')
    return [dict(**p,score=v['primary'][0],box=v['primary'][1],aux=v['secondary'][0],
                 aux_box=v['secondary'][1]) for p,v in zip(images,rows,strict=True)],STILLS


def french_labels(root):
    from scripts import fire_canopy_france as archive
    result = {}
    for key,split,truth in archive.references(root):
        require(key not in result and split in ('hard','pool','extended','matched','video'),
                'Unrecognized label collection')
        label = 'unknown' if truth is None else 'smoke' if truth else 'clear'
        require(label!='clear' or split!='video','Unmarked video is not a verified negative')
        result[key] = dict(part='fr_'+split,label=label,truth=truth or [])
    require(Counter(r['label'] for r in result.values())==dict(clear=712,smoke=506,unknown=12),
            'French reference coverage changed')
    return result


def american(root):
    from scripts import fire_auxiliary_score as archive
    # Existing, opened timeline and the two published full days. No new archive queries.
    events,background = archive.join(root)
    days = [v for v in background if v['part'] in DAYS]
    require(len(events)==1887 and Counter(v['part'] for v in days)==dict(clear=1440,watch=1440),
            'Missing camera coverage')
    rows,labels = [],{}
    for r in events+days:
        name,key = r['part'],r['key']
        truth = r.get('truth',[])
        # 'clear' here is the name of a camera day, not an annotation.
        label = 'smoke' if truth else 'unknown'
        require(name in (*archive.archive.timing.PARTS,*DAYS) and key not in labels and
                (r['score']<.5 or r['alarm'] and r['base']),'Wrong archive or primary response')
        labels[key] = dict(part='us_'+name,group=r['group'],kind=r.get('kind','watchday'),
                           stamp=r['stamp'],t=r.get('t'),label=label,truth=truth)
        aux = r.get('restored',r['aux'])
        require(r['aux'] is None or r['aux']==aux,'Changed secondary response')
        rows.append(dict(key=key,file=r['file'],score=r['score'],box=r['base'] if r['alarm'] else None,
                         aux=aux,aux_box=r.get('aux_box')))
    require(sum(bool(t['truth']) for t in labels.values())==450,'US annotations changed')
    return rows,labels,archive.FRAMES


def probe(root,item,pair):
    path = root/item['file']
    require(not path.is_symlink() and path.resolve().is_relative_to(root),'Image outside archive')
    raw = path.read_bytes()
    require(fingerprint(raw)==item['key'],'Original image changed')
    p,q,box = item['score'],item['aux'],item['aux_box']
    require(_unit(p) and _unit(q) and (p<.5 or _box(item['box'])), 'Invalid full-frame scores')
    image = None
    restored = p<.5<=q and box is None
    if restored:
        image = _decode(raw)
        score,box = pair.secondary(image)
        require(score==q and _box(box),'Cannot restore secondary box from original')
    result = None
    if crop.eligible(p,q,box):
        result = crop.recheck(_decode(raw) if image is None else image,box,pair.primary)
    return dict(key=item['key'],primary=p,primary_box=item['box'] if p>=.5 else None,
                secondary=q,anchor=box,restored=restored,crop=result)


def evaluate(item,reference):
    truth = reference['truth']
    require(reference['label'] in ('clear','unknown','smoke') and
            (reference['label']=='smoke')==bool(truth) and all(_box(b) for b in truth),
            'Unclear label provenance')
    old = item['primary']>=.5
    trial = item['crop']
    add = bool(trial and trial['confirmed'])
    require(not (old and trial),'Recheck cannot override a primary')
    chosen = item['primary_box'] if old else trial['box'] if add else None
    overlap = max((iou(chosen,b) for b in truth),default=None) if chosen else None
    return dict(**item,**reference,alarm=old,added=add,trial_alarm=old or add,
                best_iou=overlap,located=overlap is not None and overlap>=.5)


def metrics(rows):
    added = [r for r in rows if r['added']]
    matched = sum(r['located'] for r in added)
    marked = sum(r['label']=='smoke' for r in added)
    clear = sum(r['label']=='clear' for r in added)
    return dict(images=len(rows),reference=dict(Counter(r['label'] for r in rows)),
                original=sum(r['alarm'] for r in rows),original_located=sum(r['alarm'] and r['located'] for r in rows),
                restored=sum(r['restored'] for r in rows),rechecked=sum(r['crop'] is not None for r in rows),
                reached=sum(bool(r['crop'] and r['crop']['score']>=.5) for r in rows),
                confirmed=len(added),confirmed_smoke=marked,confirmed_located=matched,
                confirmed_unmatched=marked-matched,confirmed_clear=clear,
                confirmed_unknown=len(added)-marked-clear,
                located_fraction_of_labeled_additions=matched/(marked+clear) if marked+clear else None,
                trial=sum(r['trial_alarm'] for r in rows),
                trial_located=sum(r['located'] for r in rows))


def first_minute(rows):
    marked = [r for r in rows if r['truth'] and 0<=r['t']<=60]
    def groups(condition):
        return len({(r['part'],r['group']) for r in marked if condition(r)})
    return dict(marked_groups=groups(lambda r:True),original_located_groups=groups(lambda r:r['alarm'] and r['located']),
                trial_located_groups=groups(lambda r:r['located']),**metrics(marked))


def run(root,out,pair):
    from scripts.fire_blind_infer import freeze
    from scripts.fire_blind_server import private_folder
    from scripts.fire_bench import PRIMARY,SECONDARY
    root = root.resolve()
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    private_folder(out)
    require([pair.primary.digest,pair.secondary.digest]==[PRIMARY,SECONDARY],'Model changed')
    fr,fr_pin = french(root)
    us,labels,us_pin = american(root)
    inputs = fr+us
    require(len(inputs)==len({r['key'] for r in inputs})==5997,'Missing or duplicated inputs')
    plan = dict(french=fr_pin,american=us_pin,models=[PRIMARY,SECONDARY],
                code={p.name:fingerprint(p.read_bytes()) for p in (Path(__file__),Path(crop.__file__))},
                inputs=fingerprint(serialize(inputs)),acceptance=False,field_evidence=False,training=False)
    pin = freeze(out/'plan.json',plan)
    raw = [probe(root,item,pair) for item in inputs]
    evidence = freeze(out/'predictions.json',dict(plan=pin,rows=raw))
    labels.update(french_labels(root))
    require(labels.keys()=={r['key'] for r in raw},'Mismatched labels')
    rows = [evaluate(p,labels[p['key']]) for p in raw]
    by_part = {k:metrics([v for v in rows if v['part']==k]) for k in sorted({r['part'] for r in rows})}
    station = [r for r in rows if r['part'] in {'us_'+d for d in DAYS}]
    timeline = [r for r in rows[len(fr):] if r['kind']!='watchday']
    additions = [r for r in rows if r['added']]
    detail = freeze(out/'additions.json',dict(predictions=evidence,rows=additions))
    report = dict(plan=pin,predictions=evidence,details=detail,by_part=by_part,
                  french=metrics(rows[:len(fr)]),timeline=metrics(timeline),days=metrics(station),
                  first_minute=first_minute(timeline),acceptance=False,field_evidence=False,
                  independent_fires=None,training=False,release=False)
    print(freeze(out/'report.json',report))
    for k in ('french','timeline','days','first_minute'):
        print(k,{field:report[k][field] for field in ('images','rechecked','reached','confirmed',
              'confirmed_located','confirmed_clear','confirmed_unknown')})
    return report


if __name__=='__main__':
    from scripts import fire_lens_detect
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('out',type=Path)
    args = cli.parse_args()
    os.umask(0o077)
    fire_lens_detect.init()
    run(args.root,args.out,fire_lens_detect.pair)
