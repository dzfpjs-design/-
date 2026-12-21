"""Locate added prompts and first-visible detections on the exact PyroNear exposure."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from zipfile import crc32

from scripts import fire_external_fetch as archive, fire_shift_packets as packets
from scripts.fire_shift_replay import ARMS, OFFLINE
from scripts.fire_cite_archive import check
from scripts.fire_cite_localize import annotation
from scripts.fire_occurrence_source import digest, publish, verified_json
from scripts.fire_stream_gaps import iou

SUMMARY = '07513405387369786703022cee72f581ef923ad6512ea7a25ab7c76e1e63f99a'


def roster(raw, replay):
    report = verified_json(replay/'replay-summary.json', SUMMARY)
    results = verified_json(replay/'replay-index.json', report['index'])
    manifest = verified_json(replay/'replay-plan.json', results['plan'])
    tables = packets.corpus(raw)
    check(tables.keys() == results['views'].keys() == report['records'].keys(), 'Incomplete panel')
    targets = {}
    for key, (rec, refs, frozen) in tables.items():
        changes = verified_json(replay/(key+'.json'), results['views'][key])
        check(changes['key'] == key and changes['plan'] == results['plan'], 'Wrong replay')
        retained = key in manifest['retained']
        for frame, ref, vote, pair in zip(rec['frames'], refs, frozen, changes['frames'], strict=True):
            added = pair['added']
            onset = rec['role'] == 'onset' and frame['epoch'] == rec['human']['R']
            if not added and not (retained and onset):
                continue
            file = Path(frame['frame']).with_suffix('.txt')
            member = 'pyronear2025/data/'+str(file.parent/'labels'/file.name)
            check(member not in targets and file.parts[0] in ('train', 'val'), 'Unexpected exposure')
            baseline = vote['temporal']['box']
            targets[member] = dict(key=key, t=frame['epoch'], retained=retained, first=onset,
                                   image=ref['sha256'], extra=bool(added),
                                   boxes=dict(primary=vote['yolo11n']['box'], existing=baseline,
                                              additional=added['box'] if added else baseline))
    return targets


def acquire(raw, out, targets):
    """Read only matching annotation members. Downloaded data stays in private output."""
    packets.private(out)
    with archive.archive(raw) as source:
        members = [m for m in source.infolist() if m.filename in targets]
        check(len(members) == len({m.filename for m in members}), 'Duplicate labels')
        publish(out/'location-plan.json', dict(summary=SUMMARY, archive=archive.CENTRAL_SHA,
                code=digest(Path(__file__).read_bytes()), targets=targets,
                available=sorted(m.filename for m in members), **OFFLINE))

        def transfer(m):
            check(0 < m.file_size <= 32768 and 0 < m.compress_size <= 32768 and
                  m.compress_type in (0, 8) and not m.flag_bits & 1, 'Unexpected label')
            name = digest(m.filename.encode())+'.txt'
            f = out/name
            check(not f.is_symlink(), 'Invalid label path')
            for cached in (f, raw/'首烟标注'/name):
                if cached.is_file() and not cached.is_symlink():
                    return m, f, cached.read_bytes(), None
            lo = m.header_offset
            return m, f, None, archive.request(raw, lo, lo+m.compress_size+512)

        entries = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for m, path, data, packet in pool.map(transfer, members):
                if packet is not None:
                    # One reader, with the pinned central directory; ZipFile also checks member CRC.
                    original = source.fp
                    try:
                        source.fp = archive.Segment(m.header_offset, packet)
                        data = source.read(m)
                    finally:
                        source.fp = original
                check(len(data) == m.file_size and crc32(data) == m.CRC, 'Damaged annotation')
                if not path.exists():
                    archive.save(path, data)
                entries[m.filename] = digest(data)
                if len(entries) % 25 == 0:
                    print('verified', len(entries), flush=True)
    publish(out/'locations.json', dict(entries=entries,
            plan=digest((out/'location-plan.json').read_bytes()), **OFFLINE))
    print('index', digest((out/'locations.json').read_bytes()))


def overlap(box, refs):
    if not box or not refs:
        return None
    return max(iou(box, label) for label in refs)


def score(out, targets, pin):
    index = verified_json(out/'locations.json', pin)
    plan = verified_json(out/'location-plan.json', index['plan'])
    check(plan['targets'] == targets and plan['code'] == digest(Path(__file__).read_bytes()) and
          plan['available'] == sorted(index['entries']), 'Changed label coverage')
    rows = []
    for name, t in targets.items():
        refs = []
        if name in index['entries']:
            data = (out/(digest(name.encode())+'.txt')).read_bytes()
            check(digest(data) == index['entries'][name], 'Changed location')
            refs = [annotation(line) for line in data.splitlines() if line.strip()]
            check(bool(refs), 'Missing region')
        rows.append(dict(key=t['key'], time=t['t'], added=t['extra'], first=t['first'],
                         retained=t['retained'], references=refs,
                         overlap={m:overlap(t['boxes'][m], refs) for m in ARMS},
                         prompts={m:bool(t['boxes'][m]) for m in ARMS}))
    def tally(group):
        known = [r for r in group if r['references']]
        return dict(total=len(group), annotated=len(known),
                    triggered={m:sum(r['prompts'][m] for r in known) for m in ARMS},
                    aligned={m:sum((r['overlap'][m] or 0) >= .5 for r in known) for m in ARMS})
    summary = dict(first=tally([r for r in rows if r['first'] and r['retained']]),
                   new=tally([r for r in rows if r['added']]),
                   per_clip={k:tally([r for r in rows if r['added'] and r['key']==k])
                             for k in Counter(r['key'] for r in rows if r['added'])})
    publish(out/'location-summary.json', dict(index=pin, rows=rows, summary=summary, **OFFLINE))
    print('summary', digest((out/'location-summary.json').read_bytes()))


if __name__ == '__main__':
    raw, replay, out = map(Path, sys.argv[1:4])
    chosen = roster(raw, replay)
    if sys.argv[4:] == ['fetch']:
        acquire(raw, out, chosen)
    else:
        check(len(sys.argv) == 6 and sys.argv[4] == 'score', 'Expected fetch or score DIGEST')
        score(out, chosen, sys.argv[5])
