"""Replay sealed first-smoke classifiers, preserving the first prompt across cameras."""
from pathlib import Path

from scripts import fire_plume_folds as fit, fire_plume_pairs as pairs, fire_plume_vectors as vectors
from scripts import fire_peak_rank as rank, fire_peak_score as score
from scripts.fire_semantic_inputs import digest, load, require, store

BASE = 'fe15ffe9eeae053d5feabda7d830bc491bb00151bd3904b80acd1d7e754508bb'
CEILING = 'becab1081c4d6339a6dd627280779a327e99077c640152e339366cd5dd6f1962'


def original(peaks,cases,areas):
    prior = score.preceding(cases,areas)
    old = {mode:{k:v for k,items in areas.items()
                 if (v:=score.choose(items,mode,prior.get(k))) is not None} for mode in score.MODES}
    old['rise'] = score.changes(peaks,pairs.SCORES,cases,areas,pairs.PRIOR_SCORES)
    old['supplement'] = {**old['rise'],**old['three']}
    return old


def relaxed(areas,z,models):
    """Separate diagnostic without the third vote. Still require two distinct detectors."""
    out = {tag+'_pair':{} for tag in ('early','extended')}
    for k,options in areas.items():
        for tag in ('early','extended'):
            w,b = models[k.rsplit('/',1)[0]][tag]
            group = [dict(item,local=float(z[f'now/{k}/{i}']@w+b)) for i,item in enumerate(options)]
            pick = score.choose(group,'semantic',[])
            if pick:
                out[tag+'_pair'][k] = pick
    return out


def delta(baseline,other,field):
    require(baseline.keys()==other.keys(),'Different evaluation cohorts')
    a,b = ({k for k,r in rows.items() if r[field]} for rows in (baseline,other))
    return dict(gained=sorted(b-a),lost=sorted(a-b))


def compare(results,ceiling):
    first = results['existing']
    missed = {k for k,event in ceiling.items() if event['opportunities']['merged']
              and not event['opportunities']['local']}
    require({k for k,v in first['events'].items() if v['common']}==ceiling.keys()
            and all(first['events'][k]['common_located']==v['existing'] for k,v in ceiling.items()),
            'Different first-alert cohort')
    differences = {}
    for name,rows in results.items():
        events = delta(first['events'],rows['events'],'common_located')
        require(all(rows['events'][k]['common']==v['common'] for k,v in first['events'].items()),
                'Changed event eligibility')
        differences[name] = dict(events=events,recovered=sorted(missed.intersection(events['gained'])),
            **{field:delta(first['views'],rows['views'],field) for field in ('short','early','aligned')})
    return sorted(missed),differences


def run(paths,pin):
    root,work,_,peaks,out = paths
    document = load(out/'predictions.json',pin)
    _,_,prior,z,models = fit.load_models(paths,document['models'])
    require(document['code']==digest(Path(fit.__file__).read_bytes()),'Changed decision rule')
    cases,jobs,banks,areas,_ = rank.read(root,work,peaks,pairs.SCORES)
    decisions,details = fit.predict(areas,cases,prior,z,models)
    require(document['chosen']==decisions and document['regions']==details,'Prediction drift')
    old = original(peaks,cases,areas)
    require(all(old[k]==decisions[k] for k in ('existing','three')),'Changed reference method')
    chosen = {**old,**decisions,**relaxed(areas,z,models)}
    results,limits,eligible = score.measure(root,cases,jobs,banks,areas,chosen,
        {'new_area','rise','supplement','difference','joint','either'})
    frozen = load(peaks/'relative.json',BASE)
    require(frozen['results']=={k:results[k] for k in old} and limits==frozen['limits']
            and eligible==frozen['eligible'] and frozen['scores']==pairs.SCORES
            and frozen['changes']==pairs.PRIOR_SCORES,'Old replay results changed')
    ceiling = load(peaks/'relative-ceiling.json',CEILING)
    missed,differences = compare(results,ceiling['events'])
    for tag in chosen.keys()-old.keys():
        row = differences[tag]
        print(tag,'gained/lost/recovered',len(row['events']['gained']),len(row['events']['lost']),
              len(row['recovered']),'of',len(missed))
    return store(out/'comparison.json',dict(predictions=pin,reference=BASE,ceiling=CEILING,
        code=digest(Path(__file__).read_bytes()),scorer=digest(Path(score.__file__).read_bytes()),
        results=results,differences=differences,previous_misses=missed,limits=limits,eligible=eligible,
        blind=False,acceptance=False,field_evidence=False,publication=False))


if __name__=='__main__':
    p = vectors.parser()
    p.add_argument('--predictions',required=True)
    args = p.parse_args()
    print('comparison',run(vectors.inputs(args),args.predictions))
