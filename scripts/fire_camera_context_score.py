"""Paired, development-only counterfactual. A missing comparison never vetoes a response."""
from collections import Counter
import os
from pathlib import Path
import sys

from scripts import fire_camera_context as camera, fire_cite_score as cite, fire_short_score as short
from scripts import fire_tube_boxes as boxes
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

INDEX = 'cdc5feb84b3ae817cbbf59d4484d422c784fb4589018bf7f495dd86226b9a723'
MODES = ('baseline','either','both')


def permit(item, mode):
    check(mode in MODES, 'Invalid comparison')
    if not item:
        return False
    if mode=='baseline' or item['state']!='measured':
        return True
    tests = (item['bright_local'],item['fade_local'])
    return any(tests) if mode=='either' else all(tests)


def read(folder,short_dir,long_dir,tube_dir):
    idx = verified_json(folder/'index.json',INDEX)
    plan = verified_json(folder/'plan.json',idx['plan'])
    check(plan['policy']==camera.POLICY and plan['code']==boxes.dict_digest(Path(camera.__file__)),
          'Changed measurement protocol')
    data = verified_json(folder/'inputs.json',plan['inputs'])
    check(data==camera.selections(short_dir,long_dir,tube_dir) and data.keys()==idx['packets'].keys(),
          'Source predictions changed')
    for key,seq in data.items():
        raw = verified_json(folder/(key+'.json'),idx['packets'][key])
        packet = raw['value']
        check(raw['digest']==digest(boxes.bench.encode(packet)) and packet['key']==key
              and packet['plan']==idx['plan'], 'Wrong measurement')
        rows = seq['rows']
        found = {v['frame']:v for v in packet['results']}
        check(len(found)==len(packet['results']) and set(found)<=set(range(len(rows))), 'Invalid evidence')
        for i,row in enumerate(rows):
            boxes.read((short_dir,long_dir)[seq['slot']],row)
            info = found.get(i,{}).get('info',{})
            check(set(info)=={m for m in ('temporal','track') if row.get(m)},'Unpaired response')
            if i in found:
                v = found[i]
                check(v['t']==row['t'] and v['history']==camera.previous(rows,i)
                      and 0<=v['matched']<=len(v['history']), 'Incorrect history')
            row['info'] = info
        yield key,rows


def tally(votes):
    result = Counter(v['state'] for v in votes if v)
    result.update({'either':sum(permit(v,'either') for v in votes),
                   'both':sum(permit(v,'both') for v in votes),
                   'baseline':sum(permit(v,'baseline') for v in votes)})
    return result


def small(panel,rows,method):
    meta = panel['meta']
    left,right = meta['left'],meta['right']
    frames = []
    for frame,row in zip(panel['frames'],rows,strict=True):
        box = row[method]
        outputs = {mode:dict(hit=permit(row['info'].get(method),mode),box=box) for mode in MODES}
        if method=='temporal':
            check(outputs['baseline']==frame['methods'][method],'Changed short panel response')
        frames.append(dict(t=frame['t'],refs=frame['refs'],methods=outputs))
    results = {}
    for m in MODES:
        score = short.episode(frames,m,left,right)
        if method=='temporal' and m=='baseline':
            check(score==panel['results']['methods'][method], 'Changed short score')
        first = next((i for i,f in enumerate(frames)
                      if right<=f['t']<=left+60 and f['methods'][m]['hit']),None)
        results[m] = dict(first=first,**{k:score[k] for k in ('early','in_window','paired','paired_aligned')})
    return results


def transition(items):
    """Count paired losses separately, even when filtering early hits improves net totals."""
    out = {}
    for m in MODES:
        base = [v['baseline'] for v in items]
        now = [v[m] for v in items]
        pairs = list(zip(base,now,strict=True))
        changed = [(a,b) for a,b in pairs if a['paired_aligned'] and a['first']!=b['first']]
        out[m] = dict(count=len(items), **{k:sum(r[k] for r in now)
                      for k in ('early','in_window','paired','paired_aligned')},
                      lost=sum(a['paired_aligned'] and not b['paired_aligned'] for a,b in pairs),
                      gained=sum(not a['paired_aligned'] and b['paired_aligned'] for a,b in pairs),
                      removed_first=len(changed),lost_window=sum(b['first'] is None for _,b in changed))
    return out


def controls(stamps,votes):
    episodes = {m:cite.negative(stamps,[permit(v,m) for v in votes]) for m in MODES}
    start = 0
    evaluated = []
    for i,t in enumerate(stamps):
        if i and t-stamps[i-1]>cite.replay.PLAN['maximum_gap']:
            start=i
        if i-start>=3:
            evaluated.append(votes[i])
    counts = tally(evaluated)
    check(all(len(evaluated)==episodes[m]['evaluated'] and counts[m]==len(episodes[m]['triggers'])
              for m in MODES), 'Control warm-up mismatch')
    return dict(episodes=episodes,counts=counts)


def evaluate(folder,short_dir,long_dir,tube_dir):
    panels = verified_json(short_dir/'paired.json',camera.COMPARISON)['panels']
    old = verified_json(long_dir/'comparison.json',boxes.LEGACY)
    records = {r['key']:r for r in old['records'] if r['retained'] and r['split'] in ('train','val')}
    clock,_,_ = cite.validate_sources(long_dir)
    brief,extended,negative,disputed = {},{},{},{}
    arms = ('temporal','track')
    for key,rows in read(folder,short_dir,long_dir,tube_dir):
        if key in panels:
            panel = panels[key]
            if panel['meta']['kind']=='primary':
                isolated = not any(panel[k] for k in ('prior','prior_day','prior_pixels','shared_day','duplicate'))
                brief[key] = dict(isolated=isolated,arms={m:small(panel,rows,m) for m in arms})
            else:
                check(panel['meta']['kind']=='no_visible_smoke','Invalid quarantine')
                disputed[key] = {m:tally([r['info'].get(m) for r in rows]) for m in arms}
            continue
        record = records[key]
        times = [v['epoch'] for v in clock[key]['frames']]
        check([r['t'] for r in rows]==[t-times[0] for t in times],'Unmatched clock')
        if record['role']=='onset':
            human = record['human']
            outcomes = {m:cite.onset(times,[permit(r['info'].get('temporal'),m) for r in rows],human)
                        for m in MODES}
            check(outcomes['baseline']==record['methods']['temporal'],'Changed onset response')
            extended[key] = dict(bounded=human['interval_seconds']<=60 and not record['prior_group_in_range'],
                                 arms=outcomes)
        else:
            check(record['role']=='no_smoke','Unknown control')
            neg = {m:controls(times,[r['info'].get(m) for r in rows]) for m in arms}
            check(neg['temporal']['episodes']['baseline']==record['methods']['temporal'],'Control drift')
            negative[key] = neg
    check(tuple(map(len,(brief,disputed,extended,negative)))==(75,92,109,10),'Unpaired populations')
    summary = {}
    for arm in arms:
        overall = transition([p['arms'][arm] for p in brief.values()])
        isolated = transition([p['arms'][arm] for p in brief.values() if p['isolated']])
        counts = sum((n[arm]['counts'] for n in negative.values()),Counter())
        neg = {}
        for m in MODES:
            results = [n[arm]['episodes'][m] for n in negative.values()]
            neg[m] = dict(episodes=sum(len(s['episodes']) for s in results),
                          views=sum(bool(s['episodes']) for s in results),
                          triggers=sum(len(s['triggers']) for s in results),
                          evaluated=sum(s['evaluated'] for s in results),seconds=sum(s['paired_s'] for s in results))
        summary[arm] = dict(overall=overall,isolated=isolated,negative=neg,states=counts)
    for group,subset in [('legacy',list(extended.values())),('bounded',[v for v in extended.values() if v['bounded']])]:
        summary[group] = {m:dict(count=len(subset),**{k:sum(v['arms'][m][k] for v in subset)
                          for k in ('early','clean_L60','clean_R60','by_R60','by_L60')}) for m in MODES}
    return dict(index=INDEX,summary=summary,primary=brief,disputed=disputed,legacy=extended,negative=negative,
                training=False,field_evidence=False,acceptance=False)


if __name__=='__main__':
    os.umask(0o077)
    a,b,c,d,e = map(Path,sys.argv[1:])
    output = evaluate(a,b,c,d)
    publish(e,output)
    print('Frozen paired comparison',boxes.dict_digest(e))
