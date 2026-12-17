"""Compare one camera to its own previous outputs. Never overwrite a baseline alert."""
from pathlib import Path
from statistics import median
from scripts.fire_onset import read, lock, require, serialize, fingerprint
from scripts.fire_plume_inputs import file_sha, partition
from scripts.fire_plume_predict import apply, checked_plan

INPUTS = 'b7d05f674809fe5093ebd7f7c7be0a432b1ba42e08f9205255838b1aec3f36c1'
LABELS = 'f1368af75dd7e948be3ea207768fb425836c05711041079c1e3c53aabe99079c'
# Selected only on the 22 previously studied views. No time relative to
# ignition, location, site ID or marked boxes participate in the filter.
CONTEXT = dict(seconds=600,minimum=3,margin=1.4,repeat=.4)


def adapted(current, history, rules):
    from scripts.fire_plume_predict import matches
    pred = current['prediction']
    box = apply(rules,pred,'single')
    # Every entry must be earlier and belong to this exact camera.
    seen = {current['key']}
    prior = []
    for r in history:
        age = current['stamp']-r['stamp']
        require(age>0 and r['group']==current['group'] and r['key'] not in seen,
                'Repeated, future or foreign image')
        seen.add(r['key'])
        if age<=CONTEXT['seconds'] and r['prediction']:
            prior.append(r['prediction']['single'])
    if len(prior)<CONTEXT['minimum']:
        return None,'warming'
    if not box:
        return None,'unchanged'
    now = pred['single']
    floor = median([c['score'] for c in prior])+CONTEXT['margin']
    if now['score']<=floor:
        return None,'unstable'
    if any(c['score']>rules['single']['limit'] and matches(now['box'],c['box'])
           and now['score']<=c['score']+CONTEXT['repeat'] for c in prior):
        return None,'persistent'
    return box,'review'


def seal(net):
    calibration = checked_plan(net)
    plan = dict(calibration=calibration,history=CONTEXT,input=INPUTS,truth=LABELS,
                source=file_sha(Path(__file__)))
    lock(net/'policy.json',plan)
    return plan


def stream(net, part, inputs):
    plan = seal(net)
    rules = plan['calibration']['rules']
    snapshot = read(net/part/'predictions.json')
    run = read(net/part/'run.json',snapshot['run'])
    require(run['weights']==plan['calibration']['model'] and run['code']==plan['calibration']['code']
            and run['sequence']==fingerprint(serialize(inputs)), 'Source or model changed')
    records = snapshot['results']
    require(snapshot['sha']==fingerprint(serialize(records)) and len(records)==len(inputs),
            'Incomplete forecast')
    partition(inputs)
    queues = {}
    proposals = []
    for meta,row in zip(inputs,records):
        require(meta['digest']==row['key'] and meta['stamp']==row['stamp'] and meta['group']==row['group']
                and (row['prediction'] is not None)==(row['state']=='ok'), 'Wrong observation')
        history = queues.setdefault(row['group'],[])
        box,reason = adapted(row,history,rules)
        proposals.append(dict(key=row['key'],stamp=row['stamp'],group=row['group'],state=row['state'],
             single=apply(rules,row['prediction'],'single'),fused=apply(rules,row['prediction'],'fused'),
             adaptive=box,reason=reason))
        history.append(row)
        history[:] = [x for x in history if row['stamp']-x['stamp']<=CONTEXT['seconds']]
    return proposals
