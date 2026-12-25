"""Compare matched temporal evidence with exactly the same first-alert and control clocks."""
from pathlib import Path

from scripts import fire_matched_background as data, fire_matched_fit as trial
from scripts import fire_plume_folds as folds, fire_plume_compare as previous
from scripts import fire_peak_score as score
from scripts.fire_semantic_inputs import digest, load, require, store


def run(paths,pin):
    root,work,_,peaks,old,out = paths
    sealed = load(out/'decisions.json',pin)
    require(sealed['code']==digest(Path(trial.__file__).read_bytes()),'Changed prediction code')
    plan,_,prior,z,original = folds.load_models(paths[:-1],data.MODELS)
    models = trial.read(paths,sealed['sealed'],plan)
    cases,jobs,banks,areas,_ = score.rank.read(root,work,peaks,data.pairs.SCORES)
    repeated = trial.predict(areas,cases,prior,z,original,models)
    require(all(sealed[k]==v for k,v in repeated.items()),'Different temporal decisions')
    original_choices,_ = folds.predict(areas,cases,prior,z,original)
    reference = {k:original_choices[k] for k in ('existing','early','difference')}
    require(all(v.keys()<=original_choices['early'].keys() for k,v in repeated['choices'].items()
                if k in ('both','first_change','early_history')),'Changed current-image decisions')
    chosen = {**reference,**repeated['choices']}
    results,limits,eligible = score.measure(root,cases,jobs,banks,areas,chosen,
                                            set(chosen)-{'existing','early'})
    frozen = load(old/'comparison.json',data.OLD)
    require(frozen['limits']==limits and frozen['eligible']==eligible and
            all(frozen['results'][k]==results[k] for k in reference),'Different baseline')
    ceiling = load(peaks/'relative-ceiling.json',previous.CEILING)
    missed,deltas = previous.compare(results,ceiling['events'])
    for k in trial.CHECKS:
        print(k,'gained/lost',*[len(deltas[k]['events'][v]) for v in ('gained','lost')],
              'no prior conflict',results[k]['linked']['no_known_dispute'])
    return store(out/'results.json',dict(decisions=pin,reference=data.OLD,
        coverage=repeated['coverage'],results=results,differences=deltas,previous_misses=missed,
        code=digest(Path(__file__).read_bytes()),scoring=digest(Path(score.__file__).read_bytes()),
        acceptance=False,blind=False,field_evidence=False,publication=False))


if __name__=='__main__':
    p = data.parser()
    p.add_argument('--decisions',required=True)
    a = p.parse_args()
    print('results',run(data.paths(a),a.decisions))
