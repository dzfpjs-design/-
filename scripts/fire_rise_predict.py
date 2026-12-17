"""Seal per-frame results on observation inputs, before any label comparison."""
import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2

from scripts import fire_rise_inputs as data, fire_rise_train as training
from scripts.fire_onset import read, lock, serialize, fingerprint, require

PARTS = ('timeline', 'fresh', 'extra', 'watch', 'clear', 'unseen')


def frames(root, key, input_sha=None):
    require(key in PARTS, 'Unknown review source')
    if key == 'unseen':
        require(input_sha and len(input_sha) == 64, 'Pin the untouched archive first')
        folder = root/'独立首烟'
        items = read(folder/'inputs.json', input_sha)
        require(items and all(r == data.blind(r) for r in items), 'Do not provide labels to the predictor')
    else:
        folder, items = data.source(root, key)
    return folder, [data.blind(r) for r in items]


def split(seq, n=24):
    for start in range(0, len(seq), n):
        past = start
        while past > 0 and seq[start]['stamp']-seq[past-1]['stamp'] <= 440:
            past -= 1
        yield seq[past:start+n], start-past


def chunk(folder, seq, start):
    return list(data.encoded(seq, folder, start))


def finish(meta, payloads, model, device, cutoff):
    pending = [im for _, im in payloads if im is not None]
    outputs = iter(training.predict(model, pending, device))
    result = []
    for row, (record, im) in zip(meta, payloads, strict=True):
        require(record['key'] == row['digest'], 'Lost camera alignment')
        candidates = next(outputs) if im is not None else []
        proposal = candidates[0]['box'] if candidates and candidates[0]['score'] >= cutoff else None
        result.append(dict(**record, site=row['site'], stamp=row['stamp'], group=row['group'],
                           candidates=candidates, rise=proposal))
    return result


def read_packet(path, sha):
    packet = read(path)
    require(packet['plan'] == sha and packet['sha'] == fingerprint(serialize(packet['rows'])),
            'Invalid prediction record')
    return packet['rows']


def seal(path, sha, rows):
    lock(path, dict(plan=sha, rows=rows, sha=fingerprint(serialize(rows))))


def validate(folder, rows, result):
    require(len(rows) == len(result) == len({x['key'] for x in result}), 'Missing or duplicate prediction')
    with ThreadPoolExecutor(6) as pool:
        for row, rec, actual in zip(rows, result, pool.map(
                data.plume.file_sha, (folder/r['file'] for r in rows)), strict=True):
            require(row['digest'] == actual == rec['key'] and
                    all(row[k] == rec[k] for k in ('stamp', 'site', 'group')), 'Changed original or metadata')
    by_key = {x['key']: x for x in result}
    for seq in data.plume.partition(rows):
        for i, row in enumerate(seq):
            rec = by_key[row['digest']]
            require(rec['refs'] == [seq[j]['digest'] for j in data.history(seq, i)], 'Wrong history')


def scan(root, dest, key, device, workers, input_sha=None):
    cv2.setNumThreads(1)
    model, winner = training.frozen(dest, device)
    folder, rows = frames(root, key, input_sha)
    for row in rows:
        require((folder/row['file']).resolve().is_relative_to(folder.resolve()), 'Untrusted image path')
    base = dest/key
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    chunks = base/'parts'
    chunks.mkdir(exist_ok=True)
    plan = dict(inputs=data.identity(rows), recipe=winner, part=key, device=device,
                inference=data.plume.file_sha(Path(__file__)), input_sha=input_sha if key == 'unseen' else None)
    lock(base/'plan.json', plan)
    sha = fingerprint(serialize(plan))
    by_key = {}
    def store(result):
        by_key.update({v['key']: v for v in result})
    with ThreadPoolExecutor(workers) as pool:
        pending = deque()
        def collect():
            path, meta, task = pending.popleft()
            out = finish(meta, task.result(), model, device, winner['cutoff'])
            seal(path, sha, out)
            store(out)
            if len(by_key) % 240 < len(out):
                print(key, len(by_key), len(rows), flush=True)
        for group in data.plume.partition(rows):
            for seq, start in split(group):
                path = chunks/(data.identity(seq[start:])+'.json')
                if path.exists():
                    store(read_packet(path, sha))
                    continue
                pending.append((path, seq[start:], pool.submit(chunk, folder, seq, start)))
                if len(pending) >= workers+1:
                    collect()
        while pending:
            collect()
    result = [by_key[row['digest']] for row in rows]
    validate(folder, rows, result)
    seal(base/'prediction.json', sha, result)
    print(key, len(result), Counter(x['status'] for x in result), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('root', type=Path)
    p.add_argument('out', type=Path)
    p.add_argument('parts', nargs='+', choices=PARTS)
    p.add_argument('--input-sha')
    p.add_argument('--workers', type=int, default=7)
    p.add_argument('--device', choices=['cpu', 'cuda', 'mps'], default='mps')
    args = p.parse_args()
    for key in args.parts:
        scan(args.root, args.out, key, args.device, args.workers, args.input_sha)
