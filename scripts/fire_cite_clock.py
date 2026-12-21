"""Reconcile CITE-R human intervals with public FIgLib clocks. No model outputs or image reads."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
from hashlib import file_digest
import io
import os
from pathlib import Path
import re
from statistics import median
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from scripts.fire_corpus import BASE, CREDIT, LICENSE, metadata
from scripts.fire_external_fetch import archive, CENTRAL_SHA
from scripts.fire_occurrence_source import digest, publish

BUNDLE = 'CITE-R_reproducibility_v1.0.1.zip'
SHA = 'c27636cea9102ca073b7e5792a4cf554d6880c20dd5273eb82213c29b38ce5ed'
PREFIX = 'CITE-R_eval_protocol_bundle/protocols/figlib/'
PARIS = ZoneInfo('Europe/Paris')
STAMP = '%Y_%m_%dT%H_%M_%S'


def check(value, message):
    if not value:
        raise ValueError(message)


def manual(folder):
    with (folder/BUNDLE).open('rb') as stream:
        check(file_digest(stream,'sha256').hexdigest()==SHA, 'Source bundle mismatch')
        with ZipFile(stream) as z:
            def read(name):
                return list(csv.DictReader(io.StringIO(z.read(PREFIX+name).decode('utf-8-sig'))))
            pos = read('figlib_heldout_onset_primary_v3.csv')
            neg = [v for v in read('figlib_verified_negative_review.csv')
                   if v['manual_decision']=='verified_no_smoke']
    check(len(pos)==127 and len(neg)==22 and all(
        v['manual_decision']=='valid_onset_interval' and v['model_outputs_used_for_review']=='FALSE'
        for v in pos), 'Unexpected review set')
    return pos,neg


def epoch(stamp):
    # The image names encode Paris wall time. Test it independently against
    # each original epoch. Reject both missing and ambiguous local times.
    naive = datetime.strptime(stamp,STAMP)
    aware = naive.replace(tzinfo=PARIS)
    check(aware.utcoffset()==aware.replace(fold=1).utcoffset(), 'Ambiguous or missing time')
    return int(aware.timestamp())


def indexes(base, out, sequences):
    check(len(sequences)==149 and all(re.fullmatch(r'\d{8}_[A-Za-z0-9_.-]+',s) for s in sequences),
          'Invalid or repeated camera sequence')
    catalog = base/'样本库/catalog'
    needed = sorted(s for s in sequences if not (catalog/s/'index.html').is_file())
    with ThreadPoolExecutor(4) as pool:
        check(all(pool.map(lambda s:metadata(out,s),needed)), 'Incomplete HPWREN directory')
    return {s:((out/'catalog' if s in needed else catalog)/s/'index.html').read_bytes()
            for s in sequences}


def directory(base,sequences):
    folder = base/'外部烟羽'
    check((folder/'archive-central.zip.tail').is_file(), 'Missing ZIP directory')
    groups = defaultdict(dict)
    with archive(folder) as z:
        for path in z.namelist():
            names = path.split('/')
            if len(names)<5 or names[3] not in sequences or not path.endswith('.jpg'):
                continue
            check(names[:2]==['pyronear2025','data'] and names[2] in ('train','test','val')
                  and len(names)==5, 'Unexpected public frame path')
            ts = epoch(names[4][-23:-4])
            check(ts not in groups[names[3]], 'Duplicate frame time')
            groups[names[3]][ts] = '/'.join(names[2:])
    check(groups.keys()==sequences, 'Missing sequence')
    return groups


def align(html, images, split):
    links = re.findall(rb"""href=['"]?(\d{10}(?:_(?:%2B|[+-])\d{5})?\.jpg)(?=['"\s>])""", html, re.I)
    files = {int(name[:10]):name.decode('ascii') for name in links}
    check(len(files)==len(links)>1 and files.keys()==images.keys(), 'Missing or unmatched exposure')
    check(all(path.split('/')[0]==split for path in images.values()), 'Split conflict')
    return [dict(epoch=t,original=files[t],frame=images[t]) for t in sorted(files)]


def interval(row,frames):
    ts = [f['epoch'] for f in frames]
    start = [0]+[i+1 for i,(a,b) in enumerate(zip(ts,ts[1:])) if b-a>120]
    group = int(row['contiguous_group'])
    check(0<=group<len(start), 'Invalid group')
    begin,stop = start[group],(start+[len(ts)])[group+1]
    result = {}
    for key in ('L','R'):
        index = begin+int(row[key+'_group_frame_index'])
        check(begin<=index<stop and frames[index]['frame']==row[key+'_frame'], 'Endpoint identity mismatch')
        observed = datetime.fromtimestamp(ts[index],PARIS).replace(tzinfo=None)
        check(observed.isoformat()==row[key+'_timestamp'], 'Endpoint time mismatch')
        result[key] = ts[index]
    check(result['R']-result['L']==int(row['interval_seconds'])>0, 'Invalid interval')
    return dict(**result,interval_seconds=result['R']-result['L'],group=group,
                group_first=ts[begin],group_last=ts[stop-1],confidence=row['confidence'])


def group_name(name):
    # Only an overlap screen. Generic FIRE names can describe different fires.
    match = re.fullmatch(r'(\d{8})_(.+)_([^_]+)',name)
    if not match:
        match = re.fullmatch(r'(\d{8})_(FIRE)-(.+)',name)
    check(match, 'Unknown camera naming')
    return match[1]+'_'+match[2].casefold(),match[3]


def record(row,html,images,positive):
    name = row['sequence_name']
    split = row['original_official_split' if positive else 'official_split']
    frames = align(html,images,split)
    ts = [f['epoch'] for f in frames]
    gaps = [b-a for a,b in zip(ts,ts[1:])]
    group,camera = group_name(name)
    if positive:
        evidence = interval(row,frames)
    else:
        check(int(row['frame_count'])==int(row['timestamped_frames'])==len(ts)
              and float(row['duration_min'])==round(sum(gaps)/60,3)
              and float(row['median_gap_sec'])==median(gaps)
              and float(row['max_gap_sec'])==max(gaps), 'Negative exposure metadata mismatch')
        evidence = dict(confidence=row['review_confidence'])
    return dict(name=name,day_name=group,camera=camera,split=split,role='onset' if positive else 'no_smoke',
                human=evidence,first_utc=datetime.fromtimestamp(ts[0],timezone.utc).isoformat(),
                last_utc=datetime.fromtimestamp(ts[-1],timezone.utc).isoformat(),
                span_s=sum(gaps),adjacent_le61_s=sum(g for g in gaps if g<=61),
                gaps_gt61=sum(g>61 for g in gaps),largest_gap_s=max(gaps),
                index_sha256=digest(html),directory=BASE+name+'/',frames=frames)


def counts(rows):
    groups = Counter(v['day_name'] for v in rows)
    return dict(sequences=len(rows),frames=sum(len(v['frames']) for v in rows),day_names=len(groups),
                repeated_day_names=sum(c>1 for c in groups.values()),largest_gap_s=max(v['largest_gap_s'] for v in rows),
                **{k:sum(v[k] for v in rows) for k in ('span_s','adjacent_le61_s','gaps_gt61')})


def overlap_screen(onsets, negatives):
    # A different fire name may reference the very same camera and epochs.
    # Quarantine whole sequences, including their non-overlapping frames.
    known = defaultdict(set)
    names = {r['day_name'] for r in onsets}
    dates = {r['name'][:8] for r in onsets}
    for row in onsets:
        for frame in row['frames']:
            known[row['camera'],frame['epoch']].add(row['name'])
    quarantine, kept = [], []
    for row in negatives:
        common = Counter(match for frame in row['frames']
                         for match in known[row['camera'],frame['epoch']])
        if row['day_name'] in names or common:
            quarantine.append(dict(name=row['name'],same_day_name=row['day_name'] in names,
                                   same_camera_epochs=dict(common)))
        else:
            kept.append(row)
    distinct = [r for r in kept if r['name'][:8] not in dates]
    return dict(quarantined=quarantine,remaining=[v['name'] for v in kept],
                summary=counts(kept) if kept else None,distinct_dates=[v['name'] for v in distinct],
                distinct_summary=counts(distinct) if distinct else None)


def run(base,folder):
    pos,neg = manual(folder)
    out = folder/'绝对时钟'
    out.mkdir(mode=0o700,exist_ok=True)
    check(not out.is_symlink() and not out.stat().st_mode&0o077,'Private destination required')
    sequences = {v['sequence_name'] for v in pos+neg}
    groups = directory(base,sequences)
    pages = indexes(base,out,sequences)
    def one(v,positive):
        s = v['sequence_name']
        return record(v,pages[s],groups[s],positive)
    a,b = [one(v,True) for v in pos],[one(v,False) for v in neg]
    overlap = {v['day_name'] for v in a} & {v['day_name'] for v in b}
    summary = dict(onset=counts(a),no_smoke=counts(b),overlap_day_names=len(overlap),
                   intervals_le60=sum(v['human']['interval_seconds']<=60 for v in a),
                   no_smoke_outside_overlap=counts([v for v in b if v['day_name'] not in overlap]))
    path = out/'clock.json'
    publish(path,dict(summary=summary,records=a+b,bundle=SHA,directory=CENTRAL_SHA,credit=CREDIT,license=LICENSE,
                      acceptance=False,field_evidence=False))
    proof = digest(path.read_bytes())
    result = overlap_screen(a,b)
    publish(out/'overlap.json',dict(clock=proof,acceptance=False,field_evidence=False,**result))
    print(proof,result['summary'],result['distinct_summary'])


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]),Path(sys.argv[2]))
