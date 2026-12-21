"""Verify already opened CITE-R endpoints against UCSD originals without changing a label."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import sys

from scripts import fire_cite_disputes as trial, fire_cite_native as native
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

EVIDENCE = '810ffbbfaea41fa131228e49ea879c6a403ceb0022005c17c994478e427c4a08'


def verify(root, out, download=False):
    import cv2
    from scripts.fire_bench import _decode
    from scripts.fire_corpus import BASE, request
    from scripts.fire_shift_packets import private
    from scripts.fire_tube_boxes import read

    cv2.setNumThreads(1)
    private(out)
    extra = out/'补充原帧'
    private(extra)
    old = root/'首烟标注与判读-0131/公开原帧'
    check(old.resolve() == old.absolute(), 'Unexpected source directory')
    known = {p.name: digest(p.read_bytes()) for p in old.glob('*.jpg') if not p.is_symlink()}
    check(native.score.infer.digest(known) == native.NATIVE, 'Changed prior originals')
    raw, _, tables, paired, _ = trial.load(root)
    report = verified_json(out/'evidence.json', EVIDENCE)
    check(report['records'].keys() == paired.keys(), 'Changed sample')
    work = {}
    for key in sorted(paired):
        row = tables[key][0]
        samples = report['records'][key]['observations']
        for side in ('L', 'R'):
            point = samples[side]
            frame = row['frames'][trial.neighbors(row)[side]]
            file = point['file']
            check(re.fullmatch(r'[0-9a-f]{64}\.jpg', file) and file not in work
                  and re.fullmatch(r'[a-zA-Z0-9_-]+', row['name'])
                  and re.fullmatch(r'\d{10}(?:_(?:%2B|-)\d{5})?\.jpg', frame['original'])
                  and frame['epoch'] == point['at'] == int(frame['original'][:10]),
                  'Invalid exposure identity')
            url = BASE + row['name'] + '/' + frame['original']
            work[file] = key, side, url, samples
    check(len(work) == 218 and len(set(t[2] for t in work.values())) == 218, 'Duplicate exposure')

    def inspect(file):
        key, side, url, samples = work[file]
        p = (old if file in known else extra)/file
        check(not p.is_symlink() and not p.with_suffix('.jpg.part').is_symlink(), 'Unsafe path')
        check(download or p.is_file(), 'Original unavailable offline')
        jpeg = request(url, p, jpeg=True)
        sha = digest(jpeg)
        check(file not in known or known[file] == sha, 'Original changed')
        full = _decode(jpeg)
        mirror = _decode(read(raw, samples[side]))
        view = native.same_view(full, mirror)
        h, w = mirror.shape[:2]
        down = cv2.resize(full, (w, h), interpolation=cv2.INTER_AREA)
        # Compare all nearby archived frames as a check for accidental frame substitution.
        errors = {}
        for name, entry in samples.items():
            other = _decode(read(raw, entry))
            check(other.shape == mirror.shape, 'Neighbor dimension changed')
            errors[name] = round(float(cv2.absdiff(down, other).mean()), 5)
        check(errors[side] == view['average_absolute_change'], 'Inconsistent comparison')
        closest = all(errors[side] < err for name, err in errors.items() if name != side)
        return file, dict(key=key, side=side, original=sha, reused=file in known,
                          errors=errors, closest=closest, **view)

    with ThreadPoolExecutor(3) as pool:
        rows = dict(pool.map(inspect, work))
    check(len({x['original'] for x in rows.values()}) == len(rows), 'Repeated originals')
    publish(out/'originals.json', dict(source=EVIDENCE, prior=native.NATIVE, frames=rows,
                                       **trial.baseline.OFFLINE))
    print('verified', len(rows), 'closest', sum(x['closest'] for x in rows.values()),
          digest((out/'originals.json').read_bytes()))


if __name__ == '__main__':
    os.umask(0o077)
    check(sys.argv[3:] in ([], ['--download']), 'Unexpected arguments')
    verify(Path(sys.argv[1]), Path(sys.argv[2]), bool(sys.argv[3:]))
