"""Overlap with archived alarm times only. No inference, dispatch or measured recall."""
import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from scripts.fire_alert_video import MANIFEST, checked

PLAN = 'f47459678baa4f7cafb73c90569e29f456c498af51f9c893372f08d1b8feba93'
RESPONSES = '03f2bb71365d3ba5b8e62702bf617971c2e8af5ee3535d340fcffd6b44e4fedf'


def overlap(clips, seconds):
    """One count per clip for each half-second phase. Windows can straddle the clip start."""
    if type(seconds) is not int or seconds < 3:
        raise ValueError('Period must exceed the 2.5-second window')
    times = [[Fraction(str(t)) for t in clip] for clip in clips]
    if any(t < 0 for clip in times for t in clip):
        raise ValueError('Negative exposure')
    return [sum(any((2 * t - phase) % (2 * seconds) < 5 for t in clip) for clip in times)
            for phase in range(2 * seconds)]


def trace(archive, responses):
    manifest = json.loads(checked(archive / 'manifest.json', MANIFEST))
    checked(responses / 'plan.json', PLAN)
    chain = sha256()
    groups = {'pos': [], 'neg': []}
    for desc in manifest:
        key = desc['sha256']
        payload = (responses / (key + '.json')).read_bytes()
        chain.update(sha256(payload).digest())
        one = json.loads(payload)
        if (one['key'], one['plan']) != (key, PLAN):
            raise ValueError('Different model run or video')
        groups[desc['category']].append([r['at'] for r in one['rows'] if r['alarm']])
    if chain.hexdigest() != RESPONSES:
        raise ValueError('Archived responses changed')
    return groups


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('responses', type=Path)
    args = parser.parse_args()
    for label, clips in trace(args.archive, args.responses).items():
        for step in (30, 10, 5):
            counts = overlap(clips, step)
            print(label, len(clips), step, min(counts), round(sum(counts)/len(counts), 2), max(counts))
