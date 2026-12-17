"""Reconstruct the held-out HPWREN views, including their pre-onset history.

Real frames only in timeline.json. Expected but absent minutes are explicitly
listed with null observations in timeline-gaps.json. Never infer negative labels
from missing annotations. No model, synthetic frame or future background.

Run python -m scripts.fire_timeline CORPUS PAIR_FOLDER [--download] first and
add --history to write the extended series under PAIR_FOLDER/history. Archive
credits and noncommercial conditions are those of scripts.fire_corpus.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import threading
import time

from PIL import Image

from scripts.fire_corpus import BASE, request, save, sha
from scripts.fire_pair_background import INPUTS, OUTPUT_SHA256, SIDES, checked, inputs
from scripts.fire_pair_data import LABELS, catalog, freeze, station


LIMIT, HISTORY_LIMIT = 500_000_000, 260_000_000
MAX_JPEG = 12_000_000  # Same conservative per-request bound as fire_corpus.request.
START, END = -1800, 600
MAIN_SHA = '1bcb07eca8387b85df4ed48696713d86ccb7990081338603f39a0a5fe6a31bf8'
HISTORY_SHA = '30151083a82e44134e73cecf99eca1b3d012410faa2de9ffc8d2d4199fa006cc'


class Budget:
    """Reserve the worst case before each network request, including retries."""

    def __init__(self, path, limit=LIMIT):
        self.path = path
        self.limit = limit
        self.next_request = 0.
        self.lock = threading.Lock()
        self.spent = json.loads(path.read_bytes())['spent'] if path.exists() else 0
        if type(self.spent) is not int or not 0 <= self.spent <= limit:
            raise ValueError('Invalid download budget')

    def adjust(self, delta):
        with self.lock:
            if not 0 <= self.spent + delta <= self.limit:
                raise ValueError('Download budget exhausted')
            if delta > 0:
                time.sleep(max(0., self.next_request - time.monotonic()))
                self.next_request = time.monotonic() + 1.30
            self.spent += delta
            save(self.path, {'spent': self.spent})


def original(root, group, source, budget=None):
    path = root/'frames'/group/source['name']
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Outside archive')
    url = BASE + group + '/' + source['href']
    if path.is_file():
        raw = request(url, path, jpeg=True)
    else:
        if budget is None:
            raise FileNotFoundError(path)
        for attempt in range(3):
            budget.adjust(MAX_JPEG)
            try:
                raw = request(url, path, jpeg=True)
            except subprocess.CalledProcessError as exc:
                if attempt == 2 or exc.returncode not in (6, 7, 18, 28, 35, 52, 55, 56, 92):
                    raise
                time.sleep(2**attempt)
            else:
                budget.adjust(len(raw)-MAX_JPEG)
                break
    with Image.open(BytesIO(raw)) as im:
        return dict(stamp=source['stamp'], file=path.relative_to(root).as_posix(),
                    digest=sha(raw), size=list(im.size))


def schedule(group, onset, frames, history=False):
    """Use observed UTC seconds. The nominal minute is only for missing slots."""
    site = station(group)
    slots = {}
    base = dict(event=group[:8], group=group, site=site)
    for t, source in frames.items():
        if source['stamp'] - t != onset:
            raise ValueError('View onset changed')
        if (-2450 if history else START) <= t <= END:
            minute = round(t/60)*60
            if minute in slots:
                raise ValueError('More than one frame in an archival minute')
            slots[minute] = (t, source)
    selected, gaps = [], []
    missing = 0
    first = min(-2400, min(slots, default=-2400)) if history else START
    for minute in range(first, END+1, 60):
        if minute not in slots:
            gaps.append(dict(**base, t=minute, expected_stamp=onset+minute,
                             stamp=None, file=None, digest=None, size=None, box=None,
                             box_status='missing_frame', reason='原始目录在该分钟没有窗口内画面'))
            missing += 1
            continue
        t, source = slots[minute]
        selected.append((dict(**base, t=t, gap_before=missing), source))
        missing = 0
    return selected, gaps


def annotation(row, truth, omitted):
    key = row['group'] + '/' + Path(row['file']).stem
    if key in omitted:
        return None, 'omitted'
    if key not in truth:
        return None, 'pre_onset' if row['t'] < 0 else 'missing_annotation'
    x, y, r, b = truth[key]
    width, height = row['size']
    if row['t'] < 0 or not (0 <= x < r <= width and 0 <= y < b <= height):
        raise ValueError('Conflicting annotation: '+key)
    return [x/width, y/height, r/width, b/height], 'annotated'


def crosscheck(rows, splits):
    by_file = {r['file']:r for r in rows}
    if len(by_file) != len(rows):
        raise ValueError('Repeated frame path')
    hashes = {r['digest'] for r in rows}
    for name, pairs in splits.items():
        for pair in pairs:
            for side in SIDES:
                pinned = pair[side]
                row = by_file.get(pinned['file'])
                if name not in ('test', 'preflight'):
                    if row is not None or pinned['digest'] in hashes:
                        raise ValueError('Leakage from ' + name)
                    continue
                expected_t = pair['t'] - (pair['dt'] if side == 'reference' else 0)
                if (not row or row['t'] != expected_t or any(row[k] != pair[k] for k in ('group','site','event'))
                        or any(row[k] != pinned[k] for k in ('stamp','file','digest','size'))
                        or (side == 'current' and row['box'] != pair['box'])):
                    raise ValueError('Frame or annotation differs from '+name)


def build(root, folder, download=False, history=False):
    prior = json.loads(checked(folder/'timeline.json', MAIN_SHA)) if history else None
    onsets, _, _ = inputs(folder)
    splits = {name:json.loads(checked(folder/(name+'.json'), lock))
              for name, lock in {**INPUTS, 'preflight':OUTPUT_SHA256}.items()}
    labels = {name: checked(root/'labels'/name, digest) for name, digest in LABELS.items()}
    excluded = set(labels['anshumand-mislabeled_fires.txt'].decode().split())
    omitted = set(labels['anshumand-omit_mislabeled.txt'].decode().split())
    truth = json.loads(labels['all_boxes.json'])
    if excluded.intersection(onsets):
        raise ValueError('Mislabeled view')
    selected, gaps = [], []
    for group, onset in sorted(onsets.items()):
        frames = catalog((root/'catalog'/group/'index.html').read_text())
        batch, absent = schedule(group, onset, frames, history)
        selected.extend(batch)
        gaps.extend(absent)
    out = folder/'history' if history else folder
    out.mkdir(exist_ok=True)
    budget = Budget(out/'timeline-budget.json', HISTORY_LIMIT if history else LIMIT) if download else None

    def fetch(task):
        row, source = task
        entry = {**row, **original(root, row['group'], source, budget)}
        entry['box'], entry['box_status'] = annotation(entry, truth, omitted)
        return entry

    # Fetch missing originals first; cached frames do not consume network slots.
    queue = sorted(selected, key=lambda item: (root/'frames'/item[0]['group']/item[1]['name']).exists())
    with ThreadPoolExecutor(max_workers=4) as workers:
        rows = sorted(workers.map(fetch, queue), key=lambda r:(r['group'], r['stamp']))
    crosscheck(rows, splits)
    if history and [r for r in rows if r['t'] >= START] != prior:
        raise ValueError('History does not preserve the main timeline')
    encoded = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()
    if sha(encoded) != (HISTORY_SHA if history else MAIN_SHA):
        raise ValueError('Timeline data changed; check images, annotations and timestamps')
    freeze(out/'timeline-gaps.json', gaps)
    freeze(out/'timeline.json', rows)
    return rows, gaps


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--download', action='store_true')
    parser.add_argument('--history', action='store_true', help='Extend the main series to -2450 when available')
    args = parser.parse_args()
    result, missing = build(args.root, args.folder, args.download, args.history)
    print('frames', len(result), 'views', len({r['group'] for r in result}),
          'annotated', sum(r['box'] is not None for r in result), 'missing', len(missing))
