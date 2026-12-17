"""Make a self-contained index of private local originals. No copies or uploaded imagery."""
from pathlib import Path
import argparse
import json
import os
from urllib.parse import quote

from scripts.fire_history_audit import records
from scripts.fire_history_score import quality, read, digest
from scripts.fire_pair_data import freeze
from scripts.fire_history_audit import report, stratify
from scripts.fire_pair_background import OUTPUT_SHA256, checked


def url(root, folder, name, pin):
    file = (folder/name).resolve()
    if (not file.is_relative_to(folder.resolve()) or not file.is_relative_to(root)
            or not file.is_file() or digest(file) != pin):
        raise ValueError('Invalid local image')
    return quote(file.relative_to(root).as_posix())


def incident_cases(root, camera, frames, archive):
    if not archive:
        return []
    cases = []
    pin = '39c89d60fec1aec5508f111573b81e459ba131217504c8aa75425fc09ac514b7'
    for entry in json.loads(checked(archive/'review.json', pin)):
        window = []
        for item in entry['images']:
            key = 'incident-'+item['key']
            if key in frames:
                raise ValueError('Duplicated incident frame')
            frames[key] = dict(src=url(root,camera,item['name'],item['key']),
                boxes=[], t=item['t'], time=item['stamp'], base=item['box'], temporal=item['temporal'])
            window.append(key)
        stamp = entry['date']
        title = stamp[:4]+'-'+stamp[4:6]+'-'+stamp[6:]
        scored = [v for v in entry['images'] if 0<=v['t']<=600]
        first = next((v for v in scored if v['responded']),None)
        state = 'silent' if not first else 'early' if first['t']<=60 else 'late'
        initial = entry['images'].index(first or scored[0])
        cases.append(dict(title=title, view=entry['name'], window=window, start=initial,
            distance=entry['distance'], offset=round(entry['seconds']/60), rivals=entry['others'],
            result=state))
    return cases


def review(folder, camera, source, incidents=None):
    root = folder.resolve().parent
    data = records(folder, source)
    previous = json.loads(checked(folder/'preflight.json', OUTPUT_SHA256))
    views = stratify(data['california'], {r['current']['digest'] for r in previous})
    freeze(folder/'history'/'view-scores.json', views)
    freeze(folder/'history'/'audit.json', report(data))
    score = read(folder/'history'/'score.json')
    timeline = {r['digest']: r for r in data['california']}
    frames = {}
    for key, r in timeline.items():
        img = url(root, camera, r['file'], key)
        frames[key] = dict(src=img, time=r['stamp'], boxes=r['boxes'])

    def case(r, title, view, window):
        baseline = r['p']['dual']
        combined = r['p']['combined']
        hit = quality(combined, r['boxes'])>=.5
        return dict(title=title, view=view, window=window, base=baseline,
                    first=bool(r['boxes'] and 0<=r.get('t',-1)<=60),
                    added=None if baseline else combined, stage=r['stage'],
                    result=('before' if r['background'] else 'gain' if hit and not baseline else
                            'found' if hit else 'wrong' if combined else 'miss'))

    east = []
    for r in data['france']:
        item, ref = r['source'], r['reference']
        window = []
        for photo, annotation in zip([item]+item['history'], [ref]+ref['history'], strict=True):
            key = photo['sha256']
            if annotation['file'] != photo['file'] or key in frames:
                raise ValueError('Wrong reference')
            frames[key] = dict(src=url(root, source, photo['file'], key), time=photo['timestamp'],
                               boxes=annotation['boxes'])
            window.append(key)
        east.append(case(r, r['event'], item['view']+' · '+item['source_time'][-8:].replace('-',':'),
                         window))
    west = []
    for r in timeline.values():
        if not (r['boxes'] or (r['background'] and r['p']['combined'])):
            continue
        date = r['event']
        title = date[:4]+'-'+date[4:6]+'-'+date[6:]
        name = r['group'].split('_')[-1].split('-')
        view = '-'.join(name[:2]).upper()+' · '+('+' if r['t']>=0 else '−')+str(abs(r['t']))+' 秒'
        west.append(case(r, title, view, [r['digest']]+r['previous']))

    def pair(block, field, den):
        return [block['methods'][name][field] for name in ('dual','combined')]+[block[den]]
    totals = [pair(score['france']['all'], 'located','positive_groups'),
              pair(views['views'], 'located','positive_groups'),
              pair(views['views'], 'early','early_groups'),
              pair(views['views'], 'prior_frames','background')]
    cases = incident_cases(root, camera, frames, incidents)
    content = dict(east=east, west=west, frames=frames, totals=totals, cases=cases)
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    encoded = json.dumps(content, ensure_ascii=False, separators=(',',':')).replace('<', '\\u003c')
    target = root/'外部烟羽与历史复测.html'
    if target.is_symlink():
        raise ValueError('Unexpected destination')
    from tempfile import NamedTemporaryFile
    with NamedTemporaryFile('w', encoding='utf-8', dir=root, delete=False) as tmp:
        tmp.write(template.replace('/*REVIEW_DATA*/', encoded))
    os.replace(tmp.name, target)
    print('review', len(east), len(west), len(frames))


if __name__ == '__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('folder', 'camera', 'source'):
        p.add_argument(name, type=Path)
    p.add_argument('--incidents',type=Path)
    review(**vars(p.parse_args()))
