"""Score complete precommitted camera packets against paired L/R and reviewed negatives."""
from collections import Counter
from pathlib import Path
import os
import sys

from scripts import fire_blind_infer as infer
from scripts import fire_cite_replay as replay
from scripts.fire_cite_archive import check, member
from scripts.fire_occurrence_source import digest, publish, verified_json

FRAMES = '3e15335bfe891356db7390d3f68fcd617b9e233d126983fbb4db4d19f5de7185'
BOUNDARIES = 'c71edd18acfedc69d88d3c23ace0558d6a59eaed1e67a249a8c40d24312cb7f3'
RUN = 'ccf5a2c0b0ecd8425d8d968f95795905554b910b7d98e63df9601b9f4ec0a707'
CLOCK = '3545ade4da4ebbd2c779af420e349a9cc73ad365f48c20986c8eecacbd339fe5'
OVERLAP = '53aae75c49b2da737766836a74724f983bd3137306d6d284c6723be71a40e3f9'
LINEAGE = 'cdf87e9ee900676259ab30f27fe0f639ae1a339f13126db500bc02b3dc524558'
METHODS = ('yolo11n','yolov8s','temporal','alarm','smokeynet')


def decisions(row, threshold):
    temporal = row['temporal']
    out = dict(yolo11n=row['yolo11n']['response'], yolov8s=temporal['secondary']>=threshold,
               temporal=temporal['response'], alarm=temporal['alarm'],
               smokeynet=None if row['smokeynet'] is None else row['smokeynet']['response'])
    check(all(type(v) is bool or (k=='smokeynet' and v is None) for k,v in out.items()),
          'Unknown detector decision')
    check(out['alarm']==out['yolo11n'],'Alarm is not the frozen primary detector')
    return out


def cross_gap(stamps, human):
    """The detector can see 180 s of history, but manual groups split after 120 s."""
    begin = stamps.index(human['group_first'])
    return begin>0 and replay.PLAN['maximum_gap']<stamps[begin]-stamps[begin-1]<=180


def onset(stamps, outputs, human):
    """L is last known clear and R first known visible. The actual transition lies in (L,R]."""
    left, right = human['L'], human['R']
    check(left in stamps and right in stamps and human['group_first']<=left<right<=human['group_last']
          and stamps==sorted(set(stamps)), 'Incomplete onset pair')
    check(all(v is None or type(v) is bool for v in outputs),'Unknown response')
    points = [(t,hit) for t,hit in zip(stamps,outputs,strict=True)
              if human['group_first']<=t<=human['group_last']]
    first = next((t for t,hit in points if t>=right and hit),None)
    early = any(hit for t,hit in points if t<=left)
    ambiguous = any(hit for t,hit in points if left<t<right)
    lower = None if first is None else first-right
    upper = None if first is None else first-left
    within = lower is not None and lower<=60
    guaranteed = upper is not None and upper<=60
    return dict(early=early, ambiguous=ambiguous, seconds_from_R=lower, seconds_from_L=upper,
                evaluated_at_R=outputs[stamps.index(right)] is not None,
                evaluated_at_L=outputs[stamps.index(left)] is not None,
                prior_unavailable=any(v is None for t,v in points if t<right),
                evaluated_60=any(v is not None for t,v in points if 0<=t-right<=60),
                by_R60=within, by_R300=lower is not None and lower<=300, by_L60=guaranteed,
                clean_R60=within and not (ambiguous or early),
                clean_L60=guaranteed and not (ambiguous or early))


def negative(stamps, outputs, warmup=3):
    """Split at >120 s gaps and collapse only consecutive prompts on this camera."""
    check(len(outputs)==len(stamps) and stamps==sorted(set(stamps)) and warmup>=0,'Invalid negative clock')
    start, last_hit = 0, None
    episodes, triggers = [], []
    exposure = available = passed = unavailable = 0
    for i,(t,value) in enumerate(zip(stamps,outputs,strict=True)):
        if i and t-stamps[i-1] > replay.PLAN['maximum_gap']:
            start,last_hit=i,None
        if i-start<warmup:
            continue
        # Include the first evaluated image but not the previous warmup interval.
        gap = 0 if i-start==warmup else t-stamps[i-1]
        exposure += gap
        if value is None:
            unavailable += 1
            continue
        passed += 1
        if gap and outputs[i-1] is not None:
            available += gap
        if value:
            if last_hit is None or t-last_hit>replay.PLAN['collapse_seconds']:
                episodes.append(t)
            triggers.append(t)
            last_hit=t
    return dict(episodes=episodes, triggers=triggers, exposure_s=exposure, paired_s=available,
                evaluated=passed, unavailable=unavailable)


def validate_sources(root):
    folder = root/'绝对时钟'
    records = verified_json(folder/'clock.json',CLOCK)['records']
    overlap = verified_json(folder/'overlap.json',OVERLAP)
    boundaries = verified_json(root/'boundaries.json',BOUNDARIES)['entries']
    images = verified_json(root/'frames.json',FRAMES)['entries']
    sel = verified_json(root/'selection.json',replay.SELECTION)['entries']
    index = {member(r['split']+'/'+r['name']):r for r in records}
    check(len(index)==len(records)==149 and index.keys()==images.keys()==boundaries.keys()==sel.keys(),
          'Changed camera references')
    for k,r in index.items():
        f = images[k]
        times = [it['epoch'] for it in r['frames']]
        check(f['time']==sel[k]['time']==[t-times[0] for t in times] and
              f['source']==sel[k]['source']==['pyronear2025/data/'+it['frame'] for it in r['frames']],
              'Absolute exposure times or names disagree')
        check(len(f['frames'])==len(times) and all(v['file']==digest(path.encode())+'.jpg'
              for v,path in zip(f['frames'],f['source'],strict=True)), 'Moved observation')
        b = boundaries[k]
        if b['label']=='positive':
            check(r['role']=='onset' and [times[i] for i in b['lr']]==[r['human'][side] for side in ('L','R')],
                  'Interval endpoints moved')
        else:
            check(r['role']=='no_smoke' and b['lr'] is None,'Unverified control')
    return index,images,overlap


def tally(rows):
    totals = {}
    for arm in METHODS:
        p = [r['methods'][arm] for r in rows if r['role']=='onset']
        n = [r['methods'][arm] for r in rows if r['role']=='no_smoke']
        totals[arm] = dict(onset=len(p),controls=len(n),**{
            k:sum(x[k] for x in p) for k in ('early','ambiguous','evaluated_at_L','evaluated_at_R',
                                              'prior_unavailable','evaluated_60','by_R60','by_R300',
                                              'by_L60','clean_L60','clean_R60')},
            **{k:sum(x[k] for x in n) for k in ('exposure_s','paired_s','evaluated','unavailable')},
            **{k:sum(len(x[k]) for x in n) for k in ('episodes','triggers')})
    return totals


def cohorts(root, output):
    trace = verified_json(root/'绝对时钟'/'lineage.json',LINEAGE)
    check(trace['clock']==CLOCK and trace['overlap']==OVERLAP,'Unexpected training lists')
    links = {v['name']:v for v in trace['records']}
    check(len(links)==len(output)==149 and links.keys()=={r['name'] for r in output},
          'Incomplete cross-check')
    clean, smokey_test, untouched, strict = [], [], [], []
    for r in output:
        v = links[r['name']]
        check((v['role'],v['split'])==(r['role'],r['split']), 'Source classification moved')
        if not r['retained']:
            continue
        if v['retained']:
            strict.append(r)
        if v['correction'] or v['omitted_frames'] or r['duplicates']:
            continue
        clean.append(r)
        if v['smokey_split']=='test' and not v['smokey_train_frames']:
            smokey_test.append(r)
        if not v['prior_exact'] and not v['prior_epoch_count']:
            untouched.append(r)
    return dict(no_corrections_or_repeats=tally(clean), smokeynet_test_subset=tally(smokey_test),
                no_known_exact_prior=tally(untouched), independent_candidates=tally(strict))


def packet(folder, key, images, run, expected):
    refs = images['frames']
    series = infer.Sequence(key,tuple(images['time']),tuple(f['sha256'] for f in refs),
                            folder.parent/'frames',tuple(f['file'] for f in refs))
    rows = infer.cached(folder,series,run)
    check(rows and infer.digest(rows)==expected,'Incomplete packet')
    return rows


def compare(root, pin):
    folder = root/'replay'
    predictions = verified_json(folder/'index.json',pin)
    recipe = verified_json(folder/'plan.json',RUN)
    check(predictions['run']==RUN and predictions['duplicates']==3 and recipe['policy']==replay.PLAN
          and recipe['selection']==replay.SELECTION,'Unfrozen replay')
    records,images,overlap = validate_sources(root)
    check(records.keys()==predictions['views'].keys(),'Incomplete run')
    collisions = {n for v in overlap['quarantined'] for n in v['same_camera_epochs']}
    check(len(collisions)==1,'Recheck conflicts')
    output = []
    for key,r in records.items():
        rows = packet(folder,key,images[key],RUN,predictions['views'][key])
        votes = [decisions(v,recipe['recipe']['thresholds'][1]) for v in rows]
        stamps = [x['epoch'] for x in r['frames']]
        methods = {}
        for arm in METHODS:
            values = [v[arm] for v in votes]
            methods[arm] = (onset(stamps,values,r['human']) if r['role']=='onset'
                            else negative(stamps,values))
        name = r['name']
        output.append(dict(key=key,name=name,role=r['role'],split=r['split'],camera=r['camera'],
                           day_name=r['day_name'],human=r['human'],methods=methods,
                           prior_group_in_range=r['role']=='onset' and cross_gap(stamps,r['human']),
                           duplicates=len(rows)-len(set(v['sha256'] for v in rows)),
                           retained=name not in collisions if r['role']=='onset' else name in overlap['remaining']))
    clean = [r for r in output if r['retained']]
    check(Counter(r['role'] for r in clean)==dict(onset=126,no_smoke=11),'Changed exposure cohort')
    separate = [r for r in clean if r['role']=='onset' or r['name'] in overlap['distinct_dates']]
    short = [r for r in clean if r['role']=='onset' and r['human']['interval_seconds']<=60]
    isolated = [r for r in clean if r['role']=='onset' and not r['prior_group_in_range']]
    matched = [r for r in isolated if r['human']['interval_seconds']<=60 and
               all(v['evaluated_at_L'] and v['evaluated_at_R'] for v in r['methods'].values())]
    result = dict(run=RUN, predictions=pin, frame_manifest=FRAMES, clocks=CLOCK, overlap=OVERLAP,
                  acceptance=False, field_evidence=False, all_reviewed=tally(output), deconflicted=tally(clean),
                  isolated_groups=tally(isolated), matched_short_intervals=tally(matched),
                  short_intervals=tally(short), separate_dates=tally(separate), records=output,
                  pyro_test_split=tally([r for r in clean if r['split']=='test']),
                  lineage=LINEAGE,cohorts=cohorts(root,output))
    publish(root/'comparison.json',result)
    return digest((root/'comparison.json').read_bytes())


if __name__=='__main__':
    os.umask(0o077)
    print(compare(Path(sys.argv[1]),sys.argv[2]))
