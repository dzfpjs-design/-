"""Offline ranking for a fixed-size AHI review queue. No alarms or network."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_lagthermal_eval as archive
from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_eval as old
from scripts import fire_neighborhood_signal as spatial
from scripts import fire_residual_eval as audit


DEV = tuple(sorted(data.DEV))
LATER = tuple(data.HOLDOUT)  # Already published neighborhood comparisons only
PROTOCOL = 'night-support-1'
RIDGE = 12.
MIX = (.25, .50, .75, 1.)


def features(patch, kernel):
    """Use past and current scans only. No coordinates, dates, references or cloud atlas."""
    import numpy as np
    m = spatial.measure(patch)
    v = spatial.responses(m, kernel)
    s, d = m['s'], m['matched']
    z = np.minimum(s/m['ss'], d/m['ms'])
    c = np.minimum(s, d)[:, :, 12]
    peak = z[:, :, 12]
    neighbors = z[:, :, [6, 7, 8, 11, 13, 16, 17, 18]]
    background = z[:, :, [0, 1, 2, 3, 4, 5, 9, 10, 14, 15, 19, 20, 21, 22, 23, 24]]
    gap = patch[:, 0, :, 5, 5] - patch[:, 1, :, 5, 5]
    # Saturating inputs limit the influence of extremely hot pixels.
    values = [v[k] for k in ('compact', 'intensity', 'cosine', 'blend')]
    for a in (c, peak, gap, peak-neighbors.max(axis=2), neighbors.mean(axis=2),
              background.max(axis=2), m['l'][:, :, 12], m['ms'][:, :, 0]):
        values.extend((a[-1], np.maximum(a[0], a[1])))
    values.extend((np.minimum(peak[0], peak[1]), np.abs(peak[0]-peak[1]),
                   c[-1]-np.maximum(c[0], c[1]), np.min(peak, axis=0),
                   np.mean(z[-1]>2., axis=1), np.mean(z[-1]>4., axis=1)))
    return v['blend'], np.arcsinh(np.stack(values, axis=1))


def near(points):
    return {(x+i, y+j) for x, y in points for i in (-1, 0, 1) for j in (-1, 0, 1)}


def eligible(stack, area, kernel, active, blocked):
    """Same spatial candidates, primary exclusions and recurring-source veto as baseline."""
    import numpy as np
    excluded = near(active) | blocked
    result = {}
    for xy, patch in spatial.patches(stack, area):
        baseline, matrix = features(patch, kernel)
        for j in np.flatnonzero(baseline > 0):
            point = int(xy[j, 0])+data.X0, int(xy[j, 1])+data.Y0
            if point not in excluded:
                result[point] = (float(baseline[j]), matrix[j])
    return result


def training_samples(candidates, labels, active):
    # Two independent targets: exact polar support and exact support outside
    # already matched connected components. Zero is *unconfirmed*, not no fire.
    components = data.prior.objects.groups(data.prior._regions(labels))
    covered = audit.touched(labels, active)
    uncovered = {(x, y) for i, group in enumerate(components) if i not in covered
                 for _, x, y in group}
    return [(values[1], int(p in labels), int(p in uncovered))
            for p, values in sorted(candidates.items())]


def fit(samples):
    """Day-balanced ridge logistic regression, two targets, unpenalized intercept."""
    import numpy as np
    rows = []
    weights = []
    for day, part in sorted(samples.items()):
        if not part:
            raise ValueError('no eligible candidates on '+day)
        rows.extend(part)
        weights.extend([1./len(part)]*len(part))
    if not rows:
        raise ValueError('empty training data')
    x = np.asarray([r[0] for r in rows],dtype=float)
    y = np.asarray([r[1:] for r in rows],dtype=float)
    if x.ndim != 2 or not np.isfinite(x).all() or not x.shape[1]:
        raise ValueError('invalid features')
    if y.shape != (len(rows),2) or not np.isin(y, [0,1]).all() or (y[:,1]>y[:,0]).any():
        raise ValueError('invalid support labels')
    w = np.array(weights)
    w *= len(rows)/w.sum()
    mean = np.average(x,axis=0,weights=w)
    scale = np.maximum(.08,np.sqrt(np.average((x-mean)**2,axis=0,weights=w)))
    x = np.column_stack([np.ones(len(x)), np.clip((x-mean)/scale, -4, 4)])
    penalty = np.diag([0.]+[RIDGE]*(x.shape[1]-1))
    coefficients = []
    for target in y.T:
        if np.unique(target).size < 2:
            raise ValueError('no variation in support')
        beta = np.zeros(x.shape[1])
        for _ in range(60):
            p = 1/(1+np.exp(-np.clip(x@beta,-35,35)))
            hessian = x.T @ (x*(w*p*(1-p))[:,None])+penalty
            direction = np.linalg.solve(hessian, x.T @ (w*(p-target))+penalty@beta)
            beta -= direction
            if np.max(np.abs(direction)) < 1.e-8:
                break
        else:
            raise ValueError('fit did not converge')
        coefficients.append(beta.tolist())
    return dict(mean=mean.tolist(), scale=scale.tolist(), coefficients=coefficients,
                candidates=len(rows), support=int(y[:,0].sum()), novel=int(y[:,1].sum()))


def combine(candidates, model):
    """Average log odds of the two support targets and original shape score."""
    import numpy as np
    if not candidates:
        return {}
    points = sorted(candidates)
    x = np.stack([candidates[p][1] for p in points])
    standardized = np.clip((x-model['mean'])/model['scale'], -4, 4)
    beta = np.asarray(model['coefficients'])
    score = (standardized@beta[:,1:].T+beta[:,0]).mean(axis=1)
    shape = np.log([max(candidates[p][0],1.e-5) for p in points])
    if not np.isfinite(score).all() or not np.isfinite(shape).all():
        raise ValueError('nonfinite ranking')
    # Blend comparable within-scene ranks without comparing incompatible units.
    def pct(a):
        return np.searchsorted(np.sort(a),a,side='right')/len(a)
    rank, classic = pct(score), pct(shape)
    return {p: dict(prior=candidates[p][0], support=float(rank[i]), classic=float(classic[i]))
            for i,p in enumerate(points)}


def choose(scores, active, prior, weight, *, night=True):
    if not night or not prior:
        return []
    if weight not in MIX:
        raise ValueError('invalid mixing weight')
    ranked = {p: {'score':weight*r['support']+(1.-weight)*r['classic']}
              for p,r in scores.items()}
    # Retain old approved positions if scores are scarce. Do not introduce an
    # unranked replacement or expand a sparse day's original workload.
    candidate = spatial.pick(ranked, active, len(prior), 'score')
    if len(candidate)<len(prior):
        return list(prior)
    return candidate


def freeze_training(records, day):
    """No same/future night can influence the learned template or coefficients."""
    dates = sorted(records)
    if len(dates)<3 or any(t >= day or t not in {d[0] for d in DEV} for t in dates):
        raise ValueError('training days must strictly precede the evaluated date')
    kernel = spatial.template([records[t]['profile'] for t in dates])
    historic = {d:records[d]['fixed'] for d in dates}
    samples = {}
    for d in dates:
        scene = records[d]
        pool = eligible(scene['grid'],data.AREA,kernel,scene['active'],old.recurrent(historic,d))
        samples[d] = training_samples(pool,scene['labels'],scene['active'])
    return dict(dates=dates,kernel=kernel.tolist(),fixed=sorted(old.recurrent(historic,day)),
                classifier=fit(samples))


def development(paths):
    train, validation = {}, []
    for spec in DEV:
        day = spec[0]
        base,scans = archive.read(paths,spec)
        grid = data.compose(scans)
        active,original,_ = data.baseline(base,scans,data.AREA)
        if len(train)>=3:
            model = freeze_training(train,day)
            queues = propose(grid,active,original,model,MIX)
        labels,raw,fixed = data.controls(*paths[:2],spec,base,scans)
        if len(train)>=3:
            # Rank all four predeclared alternatives before seeing this day's reference.
            validation.append(dict(day=day,trained_through=model['dates'][-1],
                metrics=compare(queues,active,labels,raw,fixed,old.strata(labels,base,lambda *_:None))))
        train[day] = dict(profile=spatial.learn_day(grid,old.singles(labels)),grid=grid,
                          active=active,labels=labels,fixed=fixed)
    model = freeze_training(train,LATER[0][0])
    totals = summarize(validation)
    # Prefer more combined components, then more exact cells, fewer remote
    # mismatches, more singletons and less change from original if still tied.
    def utility(weight):
        m = totals[str(weight)]
        return (m['combined'],m['exact'],-m['far'],m['single'],-weight)
    return dict(protocol=PROTOCOL,ridge=RIDGE,grid=MIX,walk=validation,totals=totals,
                weight=max(MIX,key=utility),model=model)


def propose(grid,active,original,model,weights,area=data.AREA):
    import numpy as np
    blocked = set(map(tuple,model['fixed']))
    pool = eligible(grid,area,np.asarray(model['kernel']),active,blocked)
    scores = combine(pool,model['classifier'])
    prior,_ = old.equal_budget(scores,active,original,'prior')
    if blocked.intersection(prior):
        raise ValueError('untrusted fallback near a recurring source')
    queues = {'prior':prior}
    for w in weights:
        queues[str(w)] = choose(scores,active,prior,w)
    for picks in queues.values():
        if len(set(picks))!=len(original) or len(picks)!=len(original) or set(picks) & near(active):
            raise ValueError('budget or primary overlap changed')
        for i,p in enumerate(picks):
            if p in near(picks[:i]):
                raise ValueError('neighbor duplicate')
    return queues


def compare(queues,active,labels,raw,fixed,strata):
    result = {}
    before = audit.touched(labels,active | set(queues['prior']))
    for name,picks in queues.items():
        exact = data.prior.metrics(picks,labels,raw,fixed)
        after = audit.touched(labels,active | set(picks))
        result[name] = dict(budget=len(picks), exact=exact['exact'], far=exact['far'],
            fixed=exact['static'], combined=len(after), gained=len(after-before),
            lost=len(before-after), replaced=len(set(picks)-set(queues['prior'])),
            **{k:len(v.intersection(picks)) for k,v in strata.items()})
    return result


def summarize(rows):
    return {k:{field:sum(r['metrics'][k][field] for r in rows) for field in fields}
            for k,fields in rows[0]['metrics'].items()}


def source_hash():
    scripts = [__file__,archive.__file__,data.__file__,old.__file__,spatial.__file__,audit.__file__,
               data.prior.__file__,data.prior.objects.__file__,data.prior.weak.__file__]
    return sha256(''.join(sha256(Path(s).read_bytes()).hexdigest() for s in scripts).encode()).hexdigest()


def encode(payload):
    return (json.dumps(payload,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()


def load_plan(root,expected):
    raw = (root/'plan.json').read_bytes()
    if sha256(raw).hexdigest()!=expected:
        raise ValueError('development plan hash mismatch')
    plan = json.loads(raw)
    if (plan['protocol']!=PROTOCOL or plan['model']['dates'] != [s[0] for s in DEV]
            or plan['weight'] not in MIX or plan['source']!=source_hash()):
        raise ValueError('model or implementation drift')
    return plan


def validate_later(spec,plan):
    if spec not in LATER or not all(d < spec[0] for d in plan['model']['dates']):
        raise ValueError('evaluation date is not a published later night')


def quality_power(picks,labels,base,cloud):
    # Daily cloud composites can mark questionable cells but cannot establish
    # the exact cloud cover at a ten-minute scan.
    levels = {p:cloud(*base.coordinates(*p)) for p in picks}
    cloudy = {p for p,n in levels.items() if n is not None and n >= 80}
    return dict(cloud_unknown=sum(n is None for n in levels.values()),
                cloudy=len(cloudy), cloudy_unconfirmed=len(cloudy-labels.keys()))


def replay(paths,spec,plan):
    validate_later(spec,plan)
    day = spec[0]
    model = plan['model']
    weight = plan['weight']
    base,scans = archive.read(paths,spec)
    grid = data.compose(scans)
    active,original,valid = data.baseline(base,scans,data.AREA)
    queues = propose(grid,active,original,model,(weight,))
    queues['candidate'] = queues.pop(str(weight))

    # Test a full review window over open water, even when the historical
    # ocean queue had no available slots.
    coast = data.prior.cloud.sources.east_coast(paths[2],False)
    for x in range(data.WATER[0],data.WATER[1]+1):
        for y in range(data.WATER[2],data.WATER[3]+1):
            lat,lon = base.coordinates(x,y)
            if lon-coast(lat)<.5:
                raise ValueError('insufficient distance from coastline')
    import numpy as np
    water,_,sea_n = data.baseline(base,scans,data.WATER)
    water_pool = eligible(grid,data.WATER,np.array(model['kernel']),water,set(map(tuple,model['fixed'])))
    water_scores = combine(water_pool,model['classifier'])
    sea = spatial.pick(water_scores,water,data.prior.weak.CAPACITY,'prior')
    offshore = choose(water_scores,water,sea,weight)

    # Only now allow the current reference and previous evaluation records.
    sealed = json.loads((paths[0]/'independent'/f'{day}.review.json').read_text())
    if queues['prior'] != list(map(tuple,sealed['picks']['guarded'])):
        raise ValueError('historical queue mismatch on '+day)
    labels,raw,fixed,cloud = audit.overpass(paths,spec,base,scans)
    strata = old.strata(labels,base,cloud)
    metrics = compare(queues,active,labels,raw,fixed,strata)
    for key,picks in queues.items():
        metrics[key].update(quality_power(picks,labels,base,cloud))
    if any(metrics['prior'][k]!=v for k,v in sealed['methods']['guarded'].items()
           if k in metrics['prior']):
        raise ValueError('reference drift on '+day)
    groups = data.prior.objects.groups(data.prior._regions(labels))
    changes = []
    prior = audit.touched(labels,active | set(queues['prior']))
    revised = audit.touched(labels,active | set(queues['candidate']))
    for i in sorted(prior.symmetric_difference(revised)):
        coords = {(x,y) for _,x,y in groups[i]}
        changes.append(dict(cells=sorted(coords),gain=i in revised,
                            weak_clear=bool(coords & strata['weak_clear'])))
    return dict(day=day, valid=valid, references=len(groups), primary=len(audit.touched(labels,active)),
                marine=sea_n, offshore=len(offshore), prior_offshore=len(sea),
                queues=queues, metrics=metrics, changes=changes)


def evaluate(paths,root,expected):
    plan = load_plan(root,expected)
    base,scans = archive.read(paths,audit.DAY)
    if data.night(base,scans):
        raise ValueError('unexpected illumination')
    active,_,_,valid = data.prior.predict(base,scans,data.AREA)
    added = choose({},active,[],plan['weight'],night=False)
    rows = []
    for spec in LATER:
        day = spec[0]
        archive.save(root/'status.json',dict(stage='later',day=day,plan=expected))
        row = replay(paths,spec,plan)
        rows.append(row)
        archive.save(root/(day+'.json'),row)
        print(day,*(m['combined'] for m in row['metrics'].values()),flush=True)
    counts = {k:sum(r[k] for r in rows) for k in
              ('references','primary','marine','offshore','prior_offshore')}
    summary = summarize(rows)
    m = summary['prior']
    if (counts['references'],counts['primary'],m['budget'],m['combined'],m['exact']) != (550,72,178,165,97):
        raise ValueError('inconsistent reference totals')
    result = dict(protocol=PROTOCOL,plan=expected,counts=counts,metrics=summary,
                  day=dict(day=audit.DAY[0],eligible=valid,primary=len(active),added=len(added)),
                  reports={r['day']:sha256(encode(r)).hexdigest() for r in rows})
    archive.save(root/'summary.json',result)
    archive.save(root/'status.json',dict(stage='complete',plan=expected,
                 digest=sha256(encode(result)).hexdigest()))
    print(summary)


def paths_at(root):
    return tuple(root/n for n in ('邻域评估','交叉核验','云量与对照','弱热源实测'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('output',type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--develop',action='store_true')
    mode.add_argument('--evaluate',metavar='PLAN_SHA256')
    args = parser.parse_args()
    paths = paths_at(args.archive)
    root = args.output.resolve()
    if root==args.archive.resolve() or any(root.is_relative_to(p.resolve()) for p in paths):
        raise ValueError('output must not overlap input')
    if args.develop:
        root.mkdir(exist_ok=True,parents=True,mode=0o700)
        if any(root.iterdir()):
            raise ValueError('development requires a new empty directory')
        plan = development(paths)
        plan['source'] = source_hash()
        raw = encode(plan)
        with (root/'plan.json').open('xb') as f:
            f.write(raw)
        print(sha256(raw).hexdigest())
    else:
        evaluate(paths,root,args.evaluate)


if __name__=='__main__':
    main()
