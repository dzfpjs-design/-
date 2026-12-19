"""Local read-only contact sheet. No event-writing or operational connection."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from scripts.fire_extra_audit import join, sources, verified
from scripts.fire_extra_inputs import days, material, read
from scripts.fire_feature_maps import checked, store, seal
from scripts.fire_fresh_source import require

ZONE = ZoneInfo("America/Los_Angeles")
HEADS = ('primary', 'secondary', 'third')
COORDS = ('box', 'other', 'third_box')
FLAGS = ('alarm', 'existing', 'screened', 'temporal', 'good')
CASES = [('20220713', 'om-w', 59), ('20230809', 'bm-s', 0), ('20220831', 'pi-s', 480)]


def overlaps(reference, later):
    x, y, u, v = reference
    left, top, right, bottom = later
    return left <= (x+u)/2 <= right and top <= (y+v)/2 <= bottom


def later_alarms(rows, *, minute=False):
    """Descriptive only. Never use later observations in detection or training."""
    for i, candidate in enumerate(rows):
        if not candidate['screened'] or (minute and not 0 <= candidate['t'] <= 60):
            continue
        matches = [r['stamp']-candidate['stamp'] for r in rows[i+1:]
                   if r['alarm'] and 0 < r['stamp']-candidate['stamp'] <= 300
                   and r['stream'] == candidate['stream'] and overlaps(candidate['box'], r['box'])]
        yield dict(stamp=candidate['stamp'], delay=min(matches, default=None),
                   complete=rows[-1]['stamp']-candidate['stamp'] >= 300)


def retrospective(out, pin, days_pin, fog, fog_pin):
    groups = {'fog': [], 'control': [], 'days': list(later_alarms(verified(out, 'days', days_pin))),
              'new': [v for group in join(out, verified(out, 'new', pin))
                      for v in later_alarms(group['rows'], minute=True)]}
    for name, checksum in read(fog/'result.json', fog_pin)['files'].items():
        require(Path(name).name == name, 'Invalid score path')
        data = read(fog/'scores'/(name+'.json'), checksum)
        require(data['kind'] in ('fog', 'control'), 'Unexpected clip')
        groups[data['kind']].extend(later_alarms(data['rows']))
    return dict(new=pin, days=days_pin, fog=fog_pin, observations=groups)


def present(row, t, src):
    clock = datetime.fromtimestamp(row['stamp'], ZONE)
    scores = [round(100 * row[k], 2) for k in HEADS]
    return dict(t=t, time=clock.strftime('%H:%M:%S'), src=src, scores=scores,
                boxes=[row[k] for k in COORDS], **{k: bool(row[k]) for k in FLAGS})


def workload(out, days_pin):
    refs = days(out.parent)
    sources(out, 'days', refs)
    rows = verified(out, 'days', days_pin)
    for i, focus in enumerate(rows):
        if not focus['screened']:
            continue
        label = datetime.fromtimestamp(focus['stamp'], ZONE).strftime('%Y-%m-%d　值守对照 · %H:%M')
        frames = []
        for j in range(max(i-4, 0), min(i+7, len(rows))):
            row, ref = rows[j], refs[j]
            require(row['key'] == ref['sha'] and row['stamp'] == ref['stamp'], 'Shifted control')
            src = 'background/'+ref['sha']+'.jpg'
            store(out/src, checked(out.parent/ref['file'], ref['sha']))
            frames.append(present(row, row['stamp']-focus['stamp'], src))
        yield dict(label=label, rows=frames, control=True)


def images(out, pin):
    original = material(out)
    sources(out, 'new', original)
    photos = {r['key']: r for r in original}
    output = []
    for view in join(out, verified(out, 'new', pin)):
        rows = []
        for row in view['rows']:
            ref = photos.pop(row['key'])
            require(re.fullmatch(r'[0-9a-f]{64}', row['key']), 'Invalid path')
            checked(out/ref['file'], ref['sha'])
            rows.append(present(row, row['t'], ref['file']))
        camera = view['camera'].removesuffix('-mobo-c')
        date = str(view['day'])
        name = re.sub('fire$', '', view['name'], flags=re.I) or '未命名'
        label = f"{date[:4]}-{date[4:6]}-{date[6:]}　{name} · {camera.upper()}"
        case = next(((i, t) for i, (d, c, t) in enumerate(CASES) if (date, camera) == (d, c)), None)
        output.append(dict(label=label, rows=rows, case=case))
    require(not photos and sorted(x['case'][0] for x in output if x['case']) == list(range(len(CASES))),
            'Missing exposures or case studies')
    return output


def render(data):
    raw = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    return Path(__file__).with_suffix('.html').read_text(encoding='utf-8').replace('__VIEWS__', raw).encode()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('pin')
    parser.add_argument('days_pin')
    parser.add_argument('--fog', type=Path)
    parser.add_argument('--fog-pin')
    parser.add_argument('--name', default='首烟核对.html')
    args = parser.parse_args()
    require(Path(args.name).name == args.name and args.name.endswith('.html'), 'Local HTML file only')
    if args.fog:
        print('locations', seal(args.out/'later.json',
              retrospective(args.out, args.pin, args.days_pin, args.fog, args.fog_pin)))
    data = images(args.out, args.pin) + list(workload(args.out, args.days_pin))
    print(store(args.out/args.name, render(data)))
