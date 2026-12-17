"""Offline evaluation on a local, labelled frame manifest without contacting cameras.

Run with GA_SMOKE_PRIMARY_ONNX and GA_SMOKE_SECONDARY_ONNX in the environment.
Manifest: list of {origin, site, view, t (seconds), file (relative), sha256,
truth (0/1), width, height, bbox (optional pixel xyxy)}. Each site is a
separate recording. Outputs one aggregate JSON line per recording, never paths.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path
from time import perf_counter

from PIL import Image

from generic_agents.smoke_detector import SmokeDetector
from generic_agents.smoke_sequence import _aligned, _box


def evaluate(manifest: Path):
    detector = SmokeDetector.from_env()
    model_ids = [detector.primary.digest, detector.secondary.digest]
    root = manifest.parent.resolve()
    seen = set()
    rows = json.loads(manifest.read_text(encoding='utf8'))
    rows.sort(key=lambda row: (row['origin'], row['site'], float(row['t'])))
    groups = groupby(rows, key=lambda row: (row['origin'], row['site']))
    for sequence, (_, samples) in enumerate(groups, 1):
        counts = Counter()
        first = {}
        start = perf_counter()
        durations = []
        for row in samples:
            path = (root / row['file']).resolve()
            if not path.is_relative_to(root):
                raise ValueError('Frame outside manifest directory')
            data = path.read_bytes()
            digest = sha256(data).hexdigest()
            if digest != row['sha256'] or digest in seen:
                raise ValueError('Missing integrity or duplicate image')
            seen.add(digest)
            if row['truth'] not in (0, 1):
                raise ValueError('Expected labelled data')
            label = 'positive' if row['truth'] else 'negative'
            t = float(row['t'])
            stamp = datetime.fromtimestamp(t, tz=timezone.utc)
            frame_start = perf_counter()
            result = detector.analyze(data, captured_at=stamp, scope_id='evaluation',
                                      source_id=str(sequence), view_id=str(row['view']))
            durations.append(perf_counter() - frame_start)
            if result['needs_observation']:
                counts[f"{label}_observation_{result['observation_issue']}"] += 1
            if result['secondary_score'] is None:
                raise ValueError('Missing second model result')
            counts[label] += 1
            truth = None
            if row.get('bbox'):
                with Image.open(BytesIO(data)) as image:
                    w, h = image.size
                if (w, h) != (row['width'], row['height']):
                    raise ValueError('Reference frame size mismatch')
                x1, y1, x2, y2 = row['bbox']
                truth = _box((x1 / w, y1 / h, x2 / w, y2 / h))
                if truth is None:
                    raise ValueError('Invalid reference box')
                counts[f'{label}_annotated'] += 1
            if result['category'] == 'broad':
                counts[f'{label}_broad'] += 1
                if result['alarm']:
                    counts[f'{label}_broad_alarm'] += 1
            if result['follow_up'] and not result['alarm']:
                counts[f'{label}_additional_review'] += 1
            for kind, box_name in [('alarm', 'box'), ('follow_up', 'follow_up_box')]:
                if result[kind]:
                    key = f'{label}_{kind}'
                    counts[key] += 1
                    first.setdefault(key, t)
                    if truth and result[box_name] and _aligned(truth, result[box_name], .5):
                        counts[f'{key}_localized'] += 1
                        first.setdefault(f'{key}_localized', t)
        yield {'sequence': sequence, 'counts': counts, 'first_at_seconds': first,
               'mean_ms': round(1000 * sum(durations) / len(durations), 1),
               'p95_ms': round(1000 * sorted(durations)[int(.95 * len(durations))], 1),
               'model_sha256': model_ids, 'runtime_seconds': round(perf_counter() - start, 3)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    for result in evaluate(parser.parse_args().manifest):
        print(json.dumps(result, sort_keys=True), flush=True)
