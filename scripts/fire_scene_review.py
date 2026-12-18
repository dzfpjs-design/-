"""Private side-by-side reader. No run-time workspace, network request or mutable labels."""
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts import fire_scene_extent as extent
from scripts.fire_auxiliary_score import join
from scripts.fire_onset import require, read, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_feature_maps import store

SCORE = 'd6e28498df7843f6b41e0b917bc65533a74ff23dfdb7739bf5a97652fe171ff6'
TITLE = '林区烟羽影像复核'
transfer = extent.transfer


def station_names(root):
    raw = transfer.archive.clips.maps.checked(root/transfer.CASE/'sites.js',
        '69bf5c2798947575c65a1011790a7a471dfde1da657a0263be296ae7bdcb0e37').decode()
    entries, _ = json.JSONDecoder().raw_decode(raw[raw.index('{'):])
    return {code: data['name'].split(',')[0].split(' - ')[0] for code, data in entries.items()
            if 'name' in data}


def describe(row, home, root, names):
    folder = row['group'].split('_')[-1]
    code, _, compass = folder.split('-mobo')[0].split('-iqeye')[0].rpartition('-')
    direction = dict(n='北向', s='南向', w='西向', e='东向').get(compass, compass.upper())
    stamp = datetime.fromtimestamp(row['stamp'], ZoneInfo('America/Los_Angeles'))
    path = (root/row['file']).resolve()
    require(path.is_relative_to(root) and fingerprint(path.read_bytes()) == row['key'], 'Changed exposure')
    return dict(at=stamp.strftime('%Y-%m-%d %H:%M:%S'), name=names.get(code, code.upper())+' '+direction,
                image=quote(os.path.relpath(path, home)), t=row.get('t'))


def archive_cases(root, home, output):
    events, controls = join(root)
    names = station_names(root)
    items = []
    last = {}
    for row in sorted(events+controls, key=lambda r: (r['part'], r['group'], r['stamp'])):
        group = row['part'], row['group']
        prior = last.get(group)
        last[group] = row
        pred = output.pop(row['key'])
        signal = row['base'] or pred['original']
        boxes = row.get('truth', [])
        if boxes and 0 <= row['t'] <= 60:
            kind = 'hit' if any(iou(signal, b) >= .5 for b in boxes) else 'off' if signal else 'miss'
        elif row['base'] or not signal:
            continue
        elif 't' not in row:
            kind = 'day'
        elif row['kind'] == 'pre_onset':
            kind = 'before'
        else:
            continue
        frame = describe(row, home, root, names)
        frame.update(signal=signal, boxes=boxes, other=row['base'] or pred['supported'], base=bool(row['base']))
        frames = [frame]
        if prior and 0 < row['stamp']-prior['stamp'] <= 150:
            frames.insert(0, describe(prior, home, root, names))
        items.append(dict(kind=kind, frames=frames, start=len(frames)-1))
    require(not output and sum(i['kind'] in ('hit', 'off', 'miss') for i in items) == 49 and
            sum(i['kind'] == 'day' for i in items) == 24 and sum(i['kind'] == 'before' for i in items) == 2,
            'Missing historical observations')
    return items


def timelines(root, home, output):
    names = station_names(root)
    folder = root/transfer.DATES
    lock = read(folder/'lock.json', transfer.DATES_PIN)
    tags = read(folder/'truth/labels.json', lock['files']['truth/labels.json'])
    times = {r['digest']: r['t'] for r in tags}
    source = root/transfer.CASE
    plan = read(source/'plan.json', transfer.CASE_PIN)
    evidence = read(source/'c3-reading.json', plan['readings'])
    marks = {m['sha']: [v/s for v, s in zip(m['bbox'], [3072, 2048]*2, strict=True)]
             for page in evidence for m in page['evidence']}
    feeds = []
    for section in transfer.archive.clips.source.partition(transfer.photos(root)):
        frames = []
        case = section[0]['file'].startswith(transfer.CASE+'/')
        for r in section:
            key = r['digest']
            pred = output.pop(key)
            frame = describe(dict(**r, key=key, t=None if case else times[key]), home, root, names)
            frame.update(signal=pred['original'], other=pred['supported'],
                         boxes=[marks[key]] if key in marks else [])
            frames.append(frame)
        if case:
            start = next(i for i, v in enumerate(frames) if v['signal'])
            kind = 'views'
        else:
            found = [i for i, v in enumerate(frames) if v['signal'] and 0 <= v['t'] <= 60]
            start = found[0] if found else next(i for i, v in enumerate(frames) if v['t'] >= 0)
            kind = 'new' if found else 'quiet'
        feeds.append(dict(kind=kind, frames=frames, start=start))
    require(not output and len(feeds) == 14 and sum(r['kind'] == 'new' for r in feeds) == 3,
            'Missing date or camera')
    return feeds


def publish(root, home):
    report = read(home/'extent-score.json', SCORE)
    output = read(home/'extent.json', report['input'])
    rows = timelines(root, home, output['extra'])+archive_cases(root, home, output['history'])
    template = Path(__file__).with_suffix('.html').read_text()
    require(template.count('__CASES__') == 1, 'Unexpected template')
    data = json.dumps(rows, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    return store(home/(TITLE+'.html'), template.replace('__CASES__', data).encode())


if __name__ == '__main__':
    os.umask(0o077)
    print(publish(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
