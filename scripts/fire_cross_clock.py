"""Audit clocks on local, immutable camera originals. Never change an alarm timestamp."""
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

from PIL import Image

from scripts import fire_cross_registry as registry
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_fresh_source import require

LOCAL = ZoneInfo('America/Los_Angeles')
TOKEN = re.compile(r'(20\d\d)[-/]?(\d\d)[-/]?(\d\d)[ .T_-]+(\d\d):?(\d\d):?(\d\d)'
                   r'(?:\.(\d{1,6}))?\s*(PDT|PST|UTC|GMT)?')


def displayed(readings):
    if len(readings) != 1 or not .9 <= readings[0]['confidence'] <= 1:
        return None
    match = TOKEN.fullmatch(readings[0]['text'])
    if not match:
        return None
    try:
        y, m, d, h, minute, second, frac, zone = match.groups()
        stamp = datetime(int(y), int(m), int(d), int(h), int(minute), int(second),
                         int((frac or '').ljust(6, '0')))
    except ValueError:
        return None
    if zone in ('UTC', 'GMT'):
        return stamp.replace(tzinfo=timezone.utc).timestamp()
    # Only HPWREN series. Do not guess either side of a daylight saving fold.
    options = {local.timestamp() for fold in (0, 1)
               if (local := stamp.replace(tzinfo=LOCAL, fold=fold))
               and (not zone or local.tzname() == zone)
               and datetime.fromtimestamp(local.timestamp(), LOCAL).replace(tzinfo=None) == stamp}
    return options.pop() if len(options) == 1 else None


def metadata(photo):
    with Image.open(photo) as im:
        tags = im.getexif().get_ifd(34665)
    text = tags.get(36867)
    # The files in this snapshot do not identify the offset. UTC is tested
    # only as a hypothesis and is not substituted for the camera display.
    if not text or tags.get(36868) != text or tags.get(36881) or tags.get(37521):
        return None
    try:
        return datetime.strptime(text, '%Y:%m:%d %H:%M:%S').replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def photos(root):
    report = json.loads(checked(root/registry.OUT/'verification.json', registry.REPORT_SHA))
    for group, case in report['series'].items():
        for row in case['frames']:
            path = (root/row['file']).resolve()
            require(path.is_relative_to(root.resolve()) and '\n' not in str(path), 'Bad original path')
            checked(path, row['sha256'])
            yield group, case, row, path


def read_headers(root):
    source = Path(__file__).with_suffix('.swift')
    dest = root/registry.OUT/'clocks'
    with tempfile.TemporaryDirectory() as folder:
        tool = Path(folder)/'headers'
        subprocess.run(['swiftc', '-O', str(source), '-o', str(tool)], check=True, timeout=120)
        files = {}
        with subprocess.Popen([str(tool)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
            try:
                for _, _, row, path in photos(root):
                    key = row['sha256']
                    f = dest/(key+'.json')
                    if f.exists():
                        cached = json.loads(f.read_bytes())
                        require(cached['photo'] == key and cached['tool'] == digest(source.read_bytes()),
                                'Foreign header')
                    else:
                        print(path, file=p.stdin, flush=True)
                        cached = dict(photo=key, tool=digest(source.read_bytes()),
                                      readings=json.loads(p.stdout.readline()))
                    files[key] = seal(f, cached)
                    if len(files) % 40 == 0:
                        print('checked', len(files), flush=True)
                p.stdin.close()
                require(p.wait(timeout=15) == 0, 'Header tool stopped')
            finally:
                if p.poll() is None:
                    p.kill()
    return seal(dest/'index.json', dict(source=registry.REPORT_SHA, files=files,
                                        tool=digest(source.read_bytes())))


HEADERS = 'b15b0c37350271ce689705eeaecefa8ca858c81d3dfb7032423193b7ab70bf78'


def inspect(case, row, tokens, exif):
    stamp = row['stamp']
    clock = displayed(tokens)
    review = case.get('clock')
    prior = None
    if review and review['stamp'] == stamp:
        require(review['sha256'] == row['sha256'], 'Wrong reference header')
        prior = review['epoch']
    # Do not "correct" an OCR year or fill a missing header with a filename.
    exact = clock == stamp
    state = ('unreadable' if clock is None else 'exact' if exact else 'review')
    offset = None if clock is None else round(clock-case['zero'], 6)
    boundary = (offset is not None and ((0 <= offset <= 60) != (0 <= row['t'] <= 60)))
    return dict(sha=row['sha256'], relative=row['t'], display=offset, state=state,
                previous=prior is not None, manual_conflict=bool(review and review.get('affected')),
                corroborates=prior is not None and clock == prior, check_window=boundary,
                exif_delta_if_utc=None if exif is None else exif-stamp)


def evaluate(root, pin=HEADERS):
    dest = root/registry.OUT/'clocks'
    meta = json.loads(checked(dest/'index.json', pin))
    require(meta['source'] == registry.REPORT_SHA and
            meta['tool'] == digest(Path(__file__).with_suffix('.swift').read_bytes()), 'Changed source')
    files = dict(meta['files'])
    groups, summary = {}, Counter()
    for group, case, row, path in photos(root):
        key = row['sha256']
        raw = json.loads(checked(dest/(key+'.json'), files.pop(key)))
        require(raw['photo'] == key and raw['tool'] == meta['tool'], 'Mismatched clock')
        sample = inspect(case, row, raw['readings'], metadata(path))
        groups.setdefault(group, []).append(sample)
        summary[sample['state']] += 1
        summary['raw_boundary_flags'] += int(sample['check_window'])
        summary['agree_with_prior'] += int(sample['corroborates'])
        delta = sample['exif_delta_if_utc']
        summary['exif_available'] += int(delta is not None)
        summary['exif_not_equal_if_utc'] += int(delta is not None and delta != 0)
    require(not files and len(groups) == 49, 'Different series')
    for rows in groups.values():
        near = [r for r in rows if -90 <= r['relative'] <= 90]
        # Separately flag groups that were already manually disputed, even
        # when another frame from that camera appears to have a correct clock.
        summary['manual_conflicts'] += int(any(r['manual_conflict'] for r in rows))
        summary['clock_triplets'] += int(not any(r['manual_conflict'] for r in rows)
                                         and all(r['state'] == 'exact' for r in near)
                                         and any(r['relative'] == 0 for r in near)
                                         and any(r['relative'] < 0 for r in near)
                                         and any(r['relative'] > 0 for r in near))
    return dict(headers=pin, code=digest(Path(__file__).read_bytes()), counts=summary, groups=groups)


if __name__ == '__main__':
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('--scan', action='store_true', help='Local macOS Vision scan, no network')
    cli.add_argument('--headers', default=HEADERS, help='Checksum from a previous local scan')
    args = cli.parse_args()
    pin = read_headers(args.root) if args.scan else args.headers
    result = evaluate(args.root, pin)
    print('headers', pin)
    print('report', seal(args.root/registry.OUT/'clocks'/'report.json', result))
    print(dict(result['counts']))
