"""Curate non-commercial research samples from the public HPWREN FIgLib archive.

Do not point this tool at a live camera or production evidence store. Files are
kept local; published outputs must respect HPWREN licensing and attribution.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import unquote

from PIL import Image

BASE = 'https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/'
CREDIT = 'Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/).'
LICENSE = 'https://www.hpwren.ucsd.edu/cc.html'
SEEN = {'20160604','20160619','20160711','20160718','20261015'}
# The fixed cutoff excludes all live material, even when later rerunning.
CUTOFF = '20261115'
FILTER = r'drill|prescri|backfire|vegmgmt|house|ship|bonhomme|flare|training|controlled|struct|jeep|range-fire|henderson'
SPACING = threading.Lock()
NEXT_REQUEST = 0.0


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    part = path.with_suffix(path.suffix+'.part')
    part.write_text(json.dumps(data, ensure_ascii=False, separators=(',',':')))
    part.replace(path)


def request(url, path, jpeg=False):
    global NEXT_REQUEST
    if not url.startswith(BASE):
        raise ValueError('Expected an archived URL')
    if path.is_file():
        if jpeg:
            check_image(path)
        return path.read_bytes()
    with SPACING:
        time.sleep(max(0., NEXT_REQUEST-time.monotonic()))
        NEXT_REQUEST = time.monotonic() + .37
    part = path.with_suffix(path.suffix+'.part')
    part.unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(['curl', '-q', '--silent', '--show-error', '--fail', '--max-time', '35',
                        '--connect-timeout','10', '--max-filesize', '12000000' if jpeg else '300000',
                        '--output', str(part), url], timeout=45, check=True)
        data = part.read_bytes()
        if jpeg:
            check_image(part)
        elif not re.search(rb'href=[^>]+(?:index\.html|\.jpg)>', data, flags=re.I):
            raise ValueError('Malformed archive page')
        part.replace(path)
        return data
    finally:
        part.unlink(missing_ok=True)


def check_image(path):
    with Image.open(path) as image:
        if image.format != 'JPEG' or not (200000 <= image.width*image.height <= 16000000):
            raise ValueError('Unexpected image')
        image.load()


def sequences(html):
    candidates = []
    for group in sorted(set(re.findall(r'href=[\'"]?(\d{8}_[A-Za-z0-9.-]+_[A-Za-z0-9.-]+)/index\.html', html))):
        day, event, camera = group.split('_')
        if day in SEEN or day > CUTOFF or re.search(FILTER, event.lower()):
            continue
        slug = re.sub(r'[^a-z0-9]', '', event.lower().split('-night')[0]).removesuffix('fire')
        if not slug or slug in {'fire','test','insidemexico','inmexico','south','la','west','rainbowfir'}:
            continue
        candidates.append((not event.lower().endswith('fire'), not camera.endswith('-c'),
                           sha(group.encode()), group, slug))
    dates, names, chosen = set(), set(), []
    for _, _, _, group, slug in sorted(candidates):
        if group[:8] not in dates and slug not in names:
            dates.add(group[:8])
            names.add(slug)
            chosen.append(group)
    return sorted(chosen, key=lambda group:sha(('v1:'+group).encode()))


def metadata(directory, group):
    try:
        request(BASE+group+'/index.html', directory/'catalog'/group/'index.html')
        return True
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def catalogue(directory, jobs):
    data = request(BASE+'index.html', directory/'archive.live.html')
    selected = sequences(data.decode())
    save(directory/'selection.json', selected)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        print('archive indexes:', sum(pool.map(lambda s: metadata(directory, s), selected)),
              'of', len(selected), flush=True)

OFFSETS = (-300, -60, 0, 60, 120, 180, 600)


def sample(html):
    images = []
    for name in re.findall(r'href=[\'"]?(\d{10}_(?:%2B|[+-])\d{5}\.jpg)', html, flags=re.I):
        stamp, offset = unquote(name[:-4]).split('_')
        images.append((int(stamp), int(offset), name))
    if len({when-t for when, t, _ in images}) != 1:
        raise ValueError('inconsistent onset')
    onset = images[0][0] - images[0][1]
    chosen = set()
    for target in OFFSETS:
        valid = [row for row in images if (row[1] < 0) == (target < 0)]
        if valid:
            best = min(valid, key=lambda row: (abs(row[1]-target), row[1]))
            if abs(best[1]-target) <= (60 if target==0 else 45):
                chosen.add(best)
    has = lambda lo, hi: any(lo <= row[1] <= hi for row in chosen)
    if not (has(-345,-1) and has(0,60) and has(135,225) and has(555,645)):
        raise ValueError('incomplete cadence')
    return onset, sorted(chosen)


def cases(directory):
    selected = sequences((directory/'archive.live.html').read_text())
    result, rejects = [], {}
    for group in selected:
        path = directory/'catalog'/group/'index.html'
        if not path.exists():
            rejects[group] = 'missing index'
            continue
        try:
            onset, frames = sample(path.read_text())
        except ValueError as error:
            rejects[group] = str(error)
            continue
        day = datetime.strptime(group[:8], '%Y%m%d').replace(tzinfo=timezone.utc)
        stamp = datetime.fromtimestamp(onset, timezone.utc)
        if abs((stamp-day).total_seconds()) > 48*3600:
            rejects[group] = 'date inconsistency'
            continue
        result.append(dict(group=group, onset=onset, images=frames))
    save(directory/'excluded.json', rejects)
    return result


def collect(directory, case):
    group, onset = case['group'], case['onset']
    day, event, camera = group.split('_')
    result = []
    try:
        for stamp, offset, name in case['images']:
            path = directory/'frames'/group/unquote(name)
            url = BASE+group+'/'+name
            raw = request(url, path, jpeg=True)
            result.append(dict(fire_id=day+'_'+event, group=group, origin='hpwren', split='blind',
                site=camera.split('-')[0], view=camera, timestamp=stamp, t=offset, truth=int(offset>=0),
                onset=onset, label_basis='onset', bbox=None, file=path.relative_to(directory).as_posix(),
                sha256=sha(raw), url=url))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return [], type(exc).__name__
    return result, ''


def build(directory, jobs):
    selected = cases(directory)
    print('matched', len(selected), flush=True)
    save(directory/'plan.json', selected)
    manifest = directory/'manifest.json'
    previous = json.loads(manifest.read_text()) if manifest.exists() else []
    completed, errors = {}, {}
    hashes = set()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        outputs = pool.map(lambda case: collect(directory, case), selected)
        for case, (rows,error) in zip(selected, outputs):
            group = case['group']
            distinct = {row['sha256'] for row in rows}
            if error:
                errors[group] = error
            elif len(distinct) != len(rows) or distinct & hashes:
                errors[group] = 'duplicate frames'
            else:
                hashes.update(distinct)
                completed[group] = rows
                if len(hashes) >= len(previous):
                    save(manifest, [r for k in sorted(completed) for r in completed[k]])
            save(directory/'status.json', dict(complete=len(completed), expected=len(selected),
                frames=len(hashes), failed=errors, updated=datetime.now(timezone.utc).isoformat()))
    print('acquired', len(completed), 'failed', len(errors), flush=True)
    return len(completed)


# Immutable research snapshots. Include source references, exact sample times,
# case assignments, proxy labels and content digests, not just counts.
LOCKS = {
    'manifest': 'f6334cee3ccc1d03c6f54a6d19e4c7e816d74d9ef597f044157733afe5a4b0d2',
    'development': '14210516fb957e47b3e968464a61de28825430e09447f3ff4bfc5ce24cdb8fa7',
    'holdout': 'ee67fe02acb50fba6b54f0e4ea772929de60ce187b35da84236f189ad8002493',
    'negative': '675f75fe0115e162497114e572b749195e47b02968272a5ccc22bde20d5ce413',
    'holdout_negative': '66e801614699f6fd1265941798d83a710522369fe28a1e3d5f6dae352ffd183f',
}


def verify(directory, name):
    rows = json.loads((directory/(name+'.json')).read_text())
    signature = sha(json.dumps(rows,sort_keys=True,separators=(',',':')).encode())
    if signature != LOCKS[name]:
        raise ValueError('Archive, codec or sample protocol differs from recorded '+name)
    for row in rows:
        path = directory/row['file']
        if sha(path.read_bytes()) != row['sha256']:
            raise ValueError('Image digest changed in '+name)
        check_image(path)
    return rows


def verify_all(directory):
    sets = {name:verify(directory, name) for name in LOCKS}
    images, ids = set(), set()
    for name, rows in sets.items():
        unique = {r['sha256'] for r in rows}
        groups = {r['fire_id'] for r in rows}
        if len(unique) != len(rows) or unique & images or groups & ids:
            raise ValueError('Overlapping source imagery or fire incident')
        images.update(unique)
        ids.update(groups)
    if {r['site'] for r in sets['development']} & {r['site'] for r in sets['holdout']}:
        raise ValueError('Station overlap between development and holdout')
    return {k:{'frames':len(rows), 'sequences': len({r['fire_id'] for r in rows})} for k,rows in sets.items()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--all', action='store_true', help='Validate every image and split offline')
    parser.add_argument('--download', action='store_true', help='Fetch HPWREN archive pages and JPEGs')
    parser.add_argument('--jobs', type=int, choices=range(1,5), default=4)
    args = parser.parse_args()
    os.umask(0o077)
    if args.download:
        args.directory.mkdir(parents=True, exist_ok=True)
        catalogue(args.directory, args.jobs)
        if build(args.directory, args.jobs) < 100:
            raise SystemExit(1)
    if args.all:
        print(verify_all(args.directory))
    else:
        verify(args.directory, 'manifest')
