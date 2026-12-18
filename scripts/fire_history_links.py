"""Link the sealed HPWREN image series to agency records, without model predictions."""
import argparse
from collections import defaultdict, Counter
import json
import os
from pathlib import Path
from uuid import UUID

from scripts.fire_corpus import sha
from scripts.fire_fresh_source import require, freeze
from scripts.fire_incident_links import resolve
from scripts.fire_incident_map import extract
from scripts.fire_incident_source import collect, query, windows

SERIES = '8fe86d4914f67a31d4d89e6f5b9c7e609940f81bb3e68ff86fbe4128965441f7'
MAP = '69bf5c2798947575c65a1011790a7a471dfde1da657a0263be296ae7bdcb0e37'
PREVIOUS = '2abb8ed2da163b51c2aab9906911f129fcc0415f13265cdd40d48134db30d296'


def pinned(path, expected):
    raw = path.read_bytes()
    require(sha(raw) == expected, 'Unexpected contents of '+path.name)
    return raw


def series(root):
    root = root.resolve()
    lock = json.loads(pinned(root/'truth/lock.json', SERIES))
    images = json.loads(pinned(root/'inputs.json', lock['inputs']))
    labels = json.loads(pinned(root/'truth/labels.json', lock['labels']))
    groups, seen, early = {}, set(), defaultdict(list)
    for image, label in zip(images, labels, strict=True):
        group, stamp = image['group'], image['stamp']
        path = (root/image['file']).resolve()
        require(path.is_relative_to(root) and image['digest']==label['digest']
                and image['digest'] not in seen and label['event']==group[:8], 'Invalid frame')
        pinned(path, image['digest'])
        seen.add(image['digest'])
        fire, view = group.rsplit('_',1)
        row = dict(group=group, site=image['site'], view=view, fire=fire, onset=stamp-label['t'])
        require(groups.setdefault(group,row)==row, 'Inconsistent archive clock')
        if 0 <= label['t'] <= 60:
            early[group].append(dict(sha=image['digest'], seconds=label['t'], boxes=len(label['boxes'])))
    require((len(groups),len(seen))==(lock['groups'],lock['images']), 'Incomplete archive')
    return [dict(**g, early=early[g['group']]) for g in groups.values()]


def track(prior, batch):
    """A candidate in a previous view can also be the same incident. Keep both records."""
    all_views, agencies, prior_ids = defaultdict(set), defaultdict(set), set()
    for row in prior + batch:
        for match in row['potential']:
            event = str(UUID(match['irwin']))
            all_views[event].add(row['group'])
            if match['agency_id']:
                agencies[match['agency_id'].strip().upper()].add(event)
    for row in prior:
        if row['linked']:
            prior_ids.add(str(UUID(row['linked'])))
    reviews = []
    for row in batch:
        matches = [m for m in row['potential'] if m['candidate']]
        evidence = []
        for match in matches:
            event = str(UUID(match['irwin']))
            agency = (match['agency_id'] or '').strip().upper()
            reasons = []
            if not match['same_name']:
                reasons.append('name')
            if not agency or not match['unique'] or len(agencies[agency]) > 1:
                reasons.append('identifier')
            if len(matches) > 1 or not row['linked'] or str(UUID(row['linked'])) != event:
                reasons.append('ambiguous')
            if event in prior_ids or len(all_views[event]) > 1:
                reasons.append('shared')
            evidence.append(dict(event=event, agency_id=agency, reasons=reasons,
                                 other_views=sorted(all_views[event]-{row['group']})))
        # These frames have already been inspected. Even a unique association
        # cannot create a new blind case or establish a human-confirmed onset.
        reviews.append(dict(**row, candidates=evidence, has_early_box=any(f['boxes'] for f in row['early']),
                            blind_eligible=False))
    return reviews


def run(series_root, map_file, prior_file, output, download=False):
    views = series(series_root)
    cameras = extract(pinned(map_file, MAP).decode(), views)['by_view']
    previous = json.loads(pinned(prior_file, PREVIOUS))['views']
    require(not {v['group'] for v in views}.intersection(v['group'] for v in previous), 'Repeated camera series')
    raw = output/'raw'
    raw.mkdir(parents=True, exist_ok=True, mode=0o700)
    agencies, receipts = [], {}
    for span in windows(views):
        key = sha(query([span]).encode())
        result = collect(raw, [span], download)
        require(bool(result), 'No agency rows returned for an expected historical span')
        receipts[key] = dict(days=[day.isoformat() for day in span], count=len(result),
                             sha=sha((raw/(key+'.json')).read_bytes()))
        agencies.extend(result)
    require(len({r['OBJECTID'] for r in agencies}) == len(agencies), 'Repeated agency row')
    ids = [UUID(r['IrwinID']) for r in agencies if r['IsValid']==1]
    require(len(set(ids))==len(ids), 'Repeated agency incident')
    records = track(previous, resolve(views, agencies, cameras))
    unique = [v for v in records if len(v['candidates'])==1 and not v['candidates'][0]['reasons']]
    summary = dict(views=len(records), agency_rows=len(agencies), statuses=dict(Counter(v['status'] for v in records)),
                   first_minute_boxes=sum(v['has_early_box'] for v in records),
                   unique_candidates=len(unique), unique_with_box=sum(v['has_early_box'] for v in unique),
                   added_blind_events=0)
    freeze(output/'review.json',dict(inventory=SERIES, map_sha=MAP, prior=PREVIOUS,
                                     queries=receipts, summary=summary, records=records))
    print(summary)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('series_root','map_file','prior_file','output'):
        parser.add_argument(field, type=Path)
    parser.add_argument('--download',action='store_true', help='Fetch missing public WFIGS day ranges')
    run(**vars(parser.parse_args()))
