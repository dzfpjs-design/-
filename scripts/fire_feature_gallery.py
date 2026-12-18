"""Read-only, local first-minute and continuous-image review. No model invocation."""
import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_crop_localization import SOURCES, read

AUDIT = '6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463'
PACIFIC = ZoneInfo('America/Los_Angeles')
# Short names from HPWREN's public station registry.
SITES = {'bh': '布歇山', 'om': '奥泰山', 'lp': '莱昂斯峰', 'pi': '洛斯皮诺斯',
         'rm': '红山', 'mlo': '拉古纳山天文台', 'syp': '圣伊内斯峰',
         'smer': '圣玛格丽塔保护区', 'bm': '大黑山'}


def site(group):
    code, angle, *_ = group.rsplit('_', 1)[1].split('-')
    direction = {'w': '西向', 'e': '东向', 'n': '北向', 's': '南向', 'tcs9': '九号机位'}
    return SITES.get(code, '山地观测站') + ' · ' + direction.get(angle, '固定机位')


def valid(box):
    return (isinstance(box, list) and len(box) == 4 and all(type(n) in (float, int) and
            isfinite(n) for n in box) and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)


def located(a, b):
    if not a:
        return False
    w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = lambda p: (p[2] - p[0]) * (p[3] - p[1])
    return w*h >= .5 * (area(a) + area(b) - w*h)


def shot(r, images):
    original, marks = r['base'], r['truth']
    added = None if original else r['temporal']
    candidate = None if original or added else r['best']
    if any(not valid(box) for box in [*marks, original, added, candidate] if box is not None):
        raise ValueError('Invalid rectangle')
    stamp = r['stamp']
    recent = []
    for key in r['refs']:
        prior = images[key]
        if prior['group'] != r['group'] or prior['stamp'] >= stamp:
            raise ValueError('Reference crosses a camera or looks ahead')
        recent.append(dict(src=prior['src'], ago=stamp - prior['stamp']))
    if len(recent) != len(set(r['refs'])):
        raise ValueError('Duplicate prior frame')
    hit = any(located(original or added, b) for b in marks)
    status = ('day' if r['kind'] == 'continuous' else
              'base' if hit and original else 'gain' if hit else 'off' if original or added else 'none')
    return dict(src=images[r['key']]['src'], refs=sorted(recent, key=lambda p: p['ago']),
                time=datetime.fromtimestamp(stamp, PACIFIC).strftime('%H:%M:%S'),
                seconds=r['seconds'], truth=marks, base=original, added=added, best=candidate, status=status)


def assemble(rows, images):
    grouped = defaultdict(list)
    daily = defaultdict(list)
    total = 0
    for r in rows:
        if r['kind'] == 'continuous':
            total += int(bool(r['base'] or r['temporal']))
            if r['temporal'] and not r['base']:
                hour = datetime.fromtimestamp(r['stamp'], PACIFIC).strftime('%Y-%m-%d %H')
                daily[hour, r['group']].append(r)
        elif r['truth'] and 0 <= r['seconds'] <= 60:
            grouped[r['group']].append(r)
    groups = []
    for name, group in grouped.items():
        captures = [shot(r, images) for r in sorted(group, key=lambda r: r['stamp'])]
        state = min((s['status'] for s in captures), key=['base', 'gain', 'off', 'none'].index)
        groups.append(dict(date=datetime.strptime(name[:8], '%Y%m%d').strftime('%Y-%m-%d'),
                           site=site(name), weak=any(r['weak'] for r in group), state=state,
                           photos=captures))
    groups.sort(key=lambda g: (['gain', 'base', 'off', 'none'].index(g['state']), g['date'], g['site']))
    hours = [dict(date=hour[:10], site=site(name), hour=hour[-2:], state='day',
                  photos=[shot(r, images) for r in sorted(group, key=lambda r: r['stamp'])])
             for (hour, name), group in sorted(daily.items())]
    return dict(groups=groups, hours=hours, total=total)


def verified_rows(root, source):
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != AUDIT:
        raise ValueError('Expected sealed temporal audit')
    rows = json.loads(raw)['rows']
    images = {}
    for part, (location, inputs, _, _) in SOURCES.items():
        folder = (root / location).resolve()
        for r in read(root, inputs):
            file = (folder / r['file']).resolve()
            if (not folder.is_relative_to(root) or not file.is_relative_to(folder)
                    or r['digest'] in images or sha256(file.read_bytes()).hexdigest() != r['digest']):
                raise ValueError('Changed or repeated image')
            relative = '../' + quote(file.relative_to(root).as_posix())
            images[r['digest']] = dict(src=relative, part=part, group=r['group'], stamp=r['stamp'])
    if len(rows) != len(images) or {r['key'] for r in rows} != set(images):
        raise ValueError('Incomplete review')
    for r in rows:
        if any(r[k] != images[r['key']][k] for k in ('part', 'group', 'stamp')):
            raise ValueError('Mismatched capture')
    return rows, images


def load(root, source):
    return assemble(*verified_rows(root, source))


def render(data):
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return template.replace('/*PAYLOAD*/', payload.replace('<', r'\u003c'))


def build(root):
    root = root.resolve()
    folder = (root / '时序特征定位').resolve()
    if not folder.is_relative_to(root):
        raise ValueError('Unexpected destination')
    data = load(root, folder / 'audit.json')
    target = folder / '烟羽变化核对.html'
    with NamedTemporaryFile(dir=folder, mode='w', encoding='utf-8', delete=False) as fp:
        fp.write(render(data))
    os.replace(fp.name, target)
    return target


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    print(build(parser.parse_args().root))
