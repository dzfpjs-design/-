"""Offline comparison on the exact JPEGs seen by the gateway. No alerts or training."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

from generic_agents.smoke_detector import _decode
from generic_agents.smoke_sequence import _unit
from scripts.fire_bench import CANDIDATE, Candidate, _read, checksum, encode, save
from scripts.fire_prior_cues import checked, load, require


def inputs(folder, plan_pin, score_pin, days, pins):
    load(folder, plan_pin, score_pin)
    plan = checked(folder/'protocol.json', plan_pin)
    scores = checked(folder/'scores.json', score_pin)
    rows = [r for name, pin in sorted(scores['parts'].items())
            for r in checked(folder/'scores'/name, pin)['rows']]
    for im, row in zip(plan['images'], rows, strict=True):
        require(im['key'] == row['key'])
        yield dict(group=im['group'], t=im['t'], source=im['source'], file=im['file'],
                   sha256=im['key'], jpeg=row['jpeg'], p=row['primary'], s=row['secondary'])

    last = None
    for day, pin in sorted(pins.items()):
        require(len(day) == 8 and day.isascii() and day.isdigit())
        items = checked(days/day/'rows.json', pin)
        require(len(items) == 1440)
        for i, item in enumerate(items):
            require(item['file'] == f'{day}/{i:04d}.jpg' and item['index'] == i and item['day'] == day
                    and (last is None or 58 <= item['stamp'] - last <= 62))
            last = item['stamp']
            yield dict(day=day, file=item['file'], sha256=item['jpeg'], jpeg=item['jpeg'],
                       p=item['row']['smoke_probability'], s=item['row']['secondary_score'])


def picture(record, library, days):
    from PIL import Image
    data = _read(days if 'day' in record else library, record)
    if 'day' not in record:
        with Image.open(BytesIO(data)) as original:
            im = original.convert('RGB')
            im.thumbnail((1280, 720))
            buf = BytesIO()
            im.save(buf, format='JPEG', quality=72, optimize=False)
            data = buf.getvalue()
    require(checksum(data) == record['jpeg'])
    return data


def compare(rows):
    groups, days = defaultdict(list), defaultdict(list)
    for r in rows:
        require(all(_unit(r[k]) for k in ('p', 's', 'third')))
        (days[r['day']] if 'day' in r else groups[r['group']]).append(r)

    def stats(series):
        def baseline(r):
            return r['p'] >= .20 or r['s'] >= .50

        def third(r):
            return r['third'] >= .50

        old = [any(map(baseline, g)) for g in series]
        new = [any(map(third, g)) for g in series]
        return dict(total=len(series), baseline=sum(old), third=sum(new),
                    added=sum(b and not a for a, b in zip(old, new)),
                    lost_if_replaced=sum(a and not b for a, b in zip(old, new)))

    windows = {}
    for name, lo, hi in [('prior', -300, 0), ('first', 0, 60), ('inclusive', 0, 61)]:
        series = [[r for r in g if lo <= r['t'] < hi] for g in groups.values()]
        require(all(series))
        windows[name] = stats(series)
    return dict(groups=windows, daily_frames={d: stats([[r] for r in g]) for d, g in days.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('folder', 'library', 'days', 'model', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--plan-sha256', required=True)
    parser.add_argument('--scores-sha256', required=True)
    parser.add_argument('--day', action='append', required=True, help='YYYYMMDD=sha256 of rows.json')
    args = parser.parse_args()
    import cv2
    cv2.setNumThreads(1)
    pins = dict(d.split('=', 1) for d in args.day)
    require(len(pins) == len(args.day))
    rows = list(inputs(args.folder, args.plan_sha256, args.scores_sha256, args.days, pins))
    args.output.mkdir(parents=True, exist_ok=True)
    model = Candidate(args.model)

    def evaluate(row):
        score, _ = model(_decode(picture(row, args.library.resolve(), args.days.resolve())))
        require(_unit(score))
        return score

    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(0, len(rows), 32):
            batch = rows[i:i+32]
            key = checksum(encode([CANDIDATE, [r['jpeg'] for r in batch]]))
            file = args.output/f'{key}.json'
            if not file.exists():
                values = list(pool.map(evaluate, batch))
                save(file, dict(key=key, scores=values, digest=checksum(encode([key, values]))))
            data = json.loads(file.read_bytes())
            require(data['key'] == key and data['digest'] == checksum(encode([key, data['scores']])))
            for r, score in zip(batch, data['scores'], strict=True):
                r['third'] = score
            if i % 320 == 0:
                print(i + len(batch), '/', len(rows), flush=True)
    report = compare(rows)
    save(args.output/'summary.json', report)
    print(json.dumps(report))


if __name__ == '__main__':
    main()
