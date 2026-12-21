"""Metadata-only exclusion screen. No inference, annotations, or image payloads."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote
from urllib.request import urlopen

from scripts.fire_cite_clock import check
from scripts.fire_corpus import SEEN
from scripts.fire_occurrence_source import digest, publish, verified_json

CLOCK = '3545ade4da4ebbd2c779af420e349a9cc73ad365f48c20986c8eecacbd339fe5'
OVERLAP = '53aae75c49b2da737766836a74724f983bd3137306d6d284c6723be71a40e3f9'
COMMIT = 'd8d52b957891de10d4bef08943535fa4f9c3cd43'
REPO = 'https://gitlab.nrp-nautilus.io/api/v4/projects/anshumand%2Fpytorch-lightning-smoke-detection/repository/files/'
FIRE = dict(train='2c257ae6872f5c65c83ac153d64502f67117ef64ef3dae6c21b0c959e1ee099f',
            validation='07812f96b8ec64d79b4fb56f138ec590f9dfe4ed57ce6a93dfa8529ce5e5b9a3',
            test='d34a1cd9f131ab65f59de5c7dc67ceb1942af30826ce03abe7f244b42a4241af')
FILES = {'train_images':'549cec66ae16139d4524562f2225376be401ed7099066b9cd750ea0cb5e95a26',
         'hem-train_images':'891b3776457e08fee4faead8627948999b850f82cd414fbca33388fb041eccde',
         'train_images_positives':'0cfb4c0f34f6abc4f7c2ed32ebe4debe0f1f9928bb549b03d686a83595303264'}
FIX = {'mislabeled_fires':'200457e8d79653ab1b0c82b930c5a5fc0d20b17ea71cbb057c18a62c4935f647',
       'omit_mislabeled':'8703386993202cf861fd036357736308ae64db5c478901cce0fb331fb8234d96'}


def exposures(names):
    points = defaultdict(set)
    for name in names:
        group, original = name.split('/')
        check(re.fullmatch(r'[0-9]{10}(?:_[+-][0-9]{5})?',original), 'Unexpected exposure')
        points[group].add(int(original[:10]))
    return points


def image_index(key):
    uri = REPO+quote('data/final_split/'+key+'_final.txt',safe='')+'/raw?ref='+COMMIT
    with urlopen(uri,timeout=25) as res:
        raw = res.read(800000)
    check(digest(raw)==FILES[key], 'Public split changed')
    return raw.decode().split()


def sources(root,pins):
    def read(key):
        raw = (root/key).read_bytes()
        pins[key] = digest(raw)
        return raw
    groups = {}
    for role,pin in FIRE.items():
        names = read('盲测/ustc-labels/'+role+'.txt').decode().split()
        check(digest(('\n'.join(names)+'\n').encode())==pin,'SmokeyNet split mismatch')
        for name in names:
            check(name not in groups,'Overlapping published groups')
            groups[name] = role
    fixes = {}
    for key,pin in FIX.items():
        raw = read('样本库/labels/anshumand-'+key+'.txt')
        check(digest(raw)==pin and raw.split()==read('样本库/labels/mhnguyen-'+key+'.txt').split(),
              'Correction metadata changed')
        fixes[key] = set(raw.decode().split())
    with ThreadPoolExecutor(3) as pool:
        trained = exposures(set().union(*pool.map(image_index,FILES)))
    return groups,trained,fixes['mislabeled_fires'],exposures(fixes['omit_mislabeled'])


def historical(root,pins):
    exact,days,known = (defaultdict(set) for _ in range(3))
    def load(name):
        raw = (root/(name+'.json')).read_bytes()
        pins[name+'.json'] = digest(raw)
        return json.loads(raw)
    def add(source,group,stamp=None,sha=None,camera=None):
        exact[group].add(source)
        days[group[:8]].add(source)
        if stamp is not None:
            check(isinstance(stamp,int) and re.fullmatch(r'[a-f0-9]{64}',sha),'Invalid identity')
            known[camera or group.rsplit('_',1)[-1],stamp].add(sha)
    for day in SEEN:
        days[day].add('prior_exclusion')
    names = sorted(p.name for p in (root/'样本库/frames').iterdir() if p.name[:8].isdigit())
    pins['样本库/frames/'] = digest('\n'.join(names).encode())
    for group in names:
        add('corpus_directory',group)
    for key in ('manifest','development','holdout'):
        for item in load('样本库/'+key):
            add('archive_'+key,item['group'],item['timestamp'],item['sha256'])
    for key in ('train','valid','test','preflight','unseen_date','history/train','history/valid'):
        for item in load('烟羽专用训练/'+key):
            for frame in ([item] if key.startswith('history/') else [item['current'],item['reference']]):
                add('local_'+key,item['group'],frame['stamp'],frame['digest'])
    for loc in ('新增序列/hpwren','首分钟补标/extra','跟踪核验','独立首烟'):
        for item in load(loc+'/inputs'):
            add(loc,item['group'],item['stamp'],item['digest'])
    work = '独立首烟时序-1219/'
    got = {v['key']:v['digest'] for v in load(work+'received')}
    for seq in load(work+'plan')['selected']:
        for frame in seq['frames']:
            key = digest((seq['group']+'/'+frame['href']).encode())
            if key in got:
                add('extended',seq['group'],frame['stamp'],got[key],seq['camera'])
    return exact,days,known


def classify(rows,overlap,public,prior):
    groups,train,fix,omit = public
    exact,days,known = prior
    # Generic FIRE names and aliases make a shared archive date a veto, not
    # an assertion of the same underlying incident. Check both conflict sides.
    collisions = set()
    for v in overlap['quarantined']:
        if v['same_camera_epochs']:
            collisions.update([v['name'],*v['same_camera_epochs']])
    used = {k[:8] for k,v in groups.items() if v in ('train','validation')} | {s[:8] for s in train}
    pyro = {r['name'][:8] for r in rows if r['split']=='train'}
    for v in rows:
        name,cam = v['name'],v['camera']
        day = name[:8]
        times = {f['epoch'] for f in v['frames']}
        role = groups.get(name,'unlisted')
        hits = len(times & train.get(name,set()))
        errors = len(times & omit.get(name,set()))
        prior_shas = [known[cam,t] for t in times if (cam,t) in known]
        flags = dict(smokey_train=role=='train' or hits,smokey_selection=role=='validation',
                     smokey_training_or_selection_date=day in used,smokey_unlisted=role=='unlisted',
                     correction=name in fix,omitted=errors,prior_day=days.get(day),
                     prior_camera_epoch=prior_shas,conflicting_clock=name in collisions,
                     overlapping_control=v['role']=='no_smoke' and name not in overlap['distinct_dates'],
                     drill='drill' in name.casefold())
        reasons = [k for k,value in flags.items() if value]
        before = not reasons
        if day in pyro:
            reasons.append('pyro_train_date')
        yield dict(name=name,role=v['role'],split=v['split'],smokey_split=role,smokey_train_frames=hits,
                   prior_exact=sorted(exact.get(name,[])),prior_day=sorted(days.get(day,[])),
                   prior_epoch_count=len(prior_shas),prior_sha_count=len(set().union(*prior_shas)),
                   correction=name in fix,omitted_frames=errors,reasons=reasons,
                   before_pyro=before,retained=not reasons)


def run(root,out):
    base = verified_json(out/'clock.json',CLOCK)
    exclusion = verified_json(out/'overlap.json',OVERLAP)
    check(exclusion['clock']==CLOCK and not base['acceptance'],'Invalid cohort')
    pins = {}
    prior = historical(root,pins)
    public = sources(root,pins)
    records = list(classify(base['records'],exclusion,public,prior))
    def remaining(role):
        return [v['name'] for v in records if v['role']==role and v['retained']]
    result = dict(clock=CLOCK,overlap=OVERLAP,records=records,inputs=pins,smokeynet_commit=COMMIT,
                  files=FILES,remaining_onset=remaining('onset'),remaining_no_smoke=remaining('no_smoke'),
                  acceptance=False,field_evidence=False,independent_image_digest_comparison=False)
    output = out/'lineage.json'
    publish(output,result)
    print(digest(output.read_bytes()),Counter(v['smokey_split'] for v in records),sum(v['retained'] for v in records))


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]),Path(sys.argv[2]))
