"""Publish a read-only, local pair viewer alongside the sealed source files."""
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote

from scripts import fire_public_replay as replay, fire_public_controls as controls
from scripts.fire_onset import read, require, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_pyro25_archive import store


def frame(home, folder, src, sha, wire, jpeg, name, truth, original=None):
    data = controls.transcode(folder, src, sha)
    require(fingerprint(data) == jpeg, 'Changed delivered frame')
    path = home/'阅片'/f'{jpeg}.jpg'
    store(path, data)
    info = dict(name=name, truth=truth, image=quote(str(path.relative_to(home))),
                primary=replay.location(wire, 'primary'), extra=replay.location(wire, 'supported'))
    if original is not None:
        info.update(raw=quote(str((folder/src).relative_to(home))), native=original)
    return info


def kind(labels, primary, extra):
    if not extra:
        return 'silent'
    if max((iou(extra, b) for b in labels), default=0) < .5:
        return 'offset' if primary else 'different'
    return 'hit' if primary else 'added'


def frames(home, paired, outcome):
    root = home.parent
    items = []
    counts = {}
    for row in paired['rows']:
        if row['flags'] or not row['labels'] or row['group'] == replay.UNCERTAIN:
            continue
        family = row['provider']
        folder = home/'NEMO' if family == 'nemo' else home
        group = row['group']
        if group not in counts:
            counts[group] = len(counts)+1
        name = ('NEMO' if family == 'nemo' else 'Pyro25 · '+family.upper())
        label = name+' · 影像组 '+str(counts[group])
        truth = [b['box'] for b in row['labels']]
        original = dict(box=replay.location(dict(wire=row['source']), 'supported'))
        item = frame(home, folder, row['file'], row['digest'], row, row['jpeg'], label, truth, original)
        item['kind'] = ('night' if group == replay.NIGHT else
                        kind(truth, item['primary'], item['extra']))
        items.append(item)
    negative = replay.restore(root, home/'干扰', outcome['locks'][0], False, verify_images=False)
    archive = replay.restore(root, home/'首分钟', outcome['locks'][1], True, verify_images=False)
    for sha, row in negative.items():
        if replay.location(row, 'supported') and not replay.location(row, 'primary'):
            item = frame(home, root/'外部干扰', row['file'], sha, row, row['jpeg'],
                         '无烟干扰 · '+row['group'][-10:], [])
            items.append(dict(item, kind='false'))
    for v in replay.minute.prefix(root):
        if not v['truth']:
            continue
        row = archive[v['key']]
        g = v['group']
        name = f"{g[:4]}-{g[4:6]}-{g[6:8]} · 档案起点后 {v['t']} 秒"
        item = frame(home, root, row['file'], v['key'], row, row['jpeg'], name, v['truth'])
        items.append(dict(item, kind='minute'))
    require(sum(v['kind']=='night' for v in items) == 4
            and sum(v['kind']=='minute' for v in items) == outcome['marked']
            and sum(v['kind']=='false' for v in items) == outcome['methods']['supported']['extra_negative']
            and sum('raw' in v for v in items) ==
            outcome['pyro']['positive']+outcome['conservative']['positive'],
            'Wrong comparison count')
    return items


def publish(home, score, historical):
    outcome = read(home/'replay.json', historical)
    require(outcome['score'] == score, 'Different comparison set')
    items = frames(home, read(home/'paired-score.json', score), outcome)
    template = Path(__file__).with_suffix('.html').read_text()
    raw = json.dumps(items, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
    require(template.count('__FRAMES__') == 1, 'Bad view template')
    body = template.replace('__FRAMES__', raw.replace('<', r'\u003c'))
    print(store(home/'烟羽识别对照.html', body.encode()))


if __name__ == '__main__':
    os.umask(0o077)
    publish(Path(sys.argv[1]).resolve(), *sys.argv[2:])
