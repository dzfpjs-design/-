"""Inspect red patches in two specific CIMSS rendered videos, strictly offline.

No radiometry, georeferencing, sensor registration, business events or alerts.
All rectangles are half-open xyxy in the ORIGINAL video. Time is playback
time. Acquisition times must be read from the printed UTC captions.
"""
from __future__ import annotations

import argparse
from collections import deque
from hashlib import file_digest
import json
from pathlib import Path

import cv2
import numpy as np


# Digest binds channel, overlay layout and timebase. No arbitrary video or URL.
_RECORDINGS = {
    '1028185555429a44331867713002b2585961f29d37be96c55a896c736e9a1ecf':
        ('35283', 1282, 964, 111, (10, 65, 1190, 425)),
    'ef0751ae369f6dbb6ec8bf505be7dd391634267303d36a82fade360710f46687':
        ('35342', 2204, 962, 273, (1112, 62, 2194, 840)),
}
# Union of station labels in right-hand panel. Keep gaps masked even when
# a label disappears and reappears during playback.
_STATIONS = ((888, 62), (949, 118), (41, 182), (114, 255), (812, 284),
             (271, 326), (563, 344), (169, 474), (512, 506), (51, 530), (657, 600))


def _mask(size, rect, station_overlay):
    keep = np.zeros(size, np.uint8)
    x1, y1, x2, y2 = rect
    keep[y1:y2, x1:x2] = 1
    if station_overlay:
        for x, y in _STATIONS:
            keep[y:y + 48, 1102 + x:1102 + x + 80] = 0
    return keep[y1:y2, x1:x2]


def _regions(mask, offset):
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    ox, oy = offset
    return [{'xyxy': [ox+x, oy+y, ox+x+w, oy+y+h], 'pixels': area}
            for x, y, w, h, area in sorted(stats[1:n].tolist(), key=lambda row: -row[4])
            if min(w, h) >= 3 and area >= 12]


def _inspect(image, keep, offset, history):
    # White/blue map outlines, black and greyscale patches and yellow/cyan
    # station labels cannot independently qualify, even in a dark frame.
    red = cv2.inRange(image, (0, 0, 145), (80, 80, 255)) & keep
    red = cv2.morphologyEx(red, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    pixels = int(red.sum())
    dark = cv2.inRange(image, (0, 0, 0), (25, 25, 25)) & keep
    valid = int(keep.sum())
    saturated = pixels * 5 > valid
    stable = np.zeros_like(red)
    if saturated:
        history.clear()
    else:
        if len(history) == 2:
            # Require the same pixels in all three frames, not just the same
            # count of red pixels somewhere else in the image.
            stable = red & history[0] & history[1]
        history.append(red)
    return dict(red_pixels=pixels, dark_percent=round(100 * int(dark.sum()) / valid, 3),
                color_flood=saturated, stable_regions=_regions(stable, offset))


def _same_caption(previous, current):
    # Both clips hold their first and last captions for several frames.
    # Compression changes a few bytes on those holds. Compare the time strip,
    # not only image digests, to avoid treating holds as independent views.
    return (previous is not None
            and int(cv2.absdiff(previous, current).sum()) < 10_000)


def analyze(path: Path, *, frames=False):
    if not path.is_file():
        raise ValueError('Expected an archived local video file')
    with path.open('rb') as stream:
        digest = file_digest(stream, 'sha256').hexdigest()
    if digest not in _RECORDINGS:
        raise ValueError('Unrecognized rendered video or layout')
    source, w, h, count, rect = _RECORDINGS[digest]
    cap = cv2.VideoCapture(str(path.resolve()))
    rows, holds = [], []
    caption = None
    history = deque(maxlen=2)
    x1, y1, x2, y2 = rect
    keep = _mask((h, w), rect, source == '35342')
    try:
        if not cap.isOpened() or cap.get(cv2.CAP_PROP_FPS) != 4:
            raise ValueError('Unexpected video timing')
        for index in range(count):
            ok, image = cap.read()
            if not ok or image.shape != (h, w, 3):
                raise ValueError('Incomplete video or unexpected geometry')
            stamp = image[37:61, 12:328] if source == '35283' else image[8:31, 1112:1420]
            if _same_caption(caption, stamp):
                holds.append(index)
                continue
            caption = stamp.copy()
            row = _inspect(image[y1:y2, x1:x2], keep, (x1, y1), history)
            row.update(frame=index, playback_seconds=index / 4,
                       stable_pixels=sum(region['pixels'] for region in row['stable_regions']))
            rows.append(row)
        if cap.read()[0]:
            raise ValueError('Unexpected extra frames')
    finally:
        cap.release()
    persistent = [row for row in rows if row['stable_regions']]
    return {
        'source': source, 'sha256': digest, 'roi_xyxy': list(rect), 'frame_count': count,
        'distinct_captions': len(rows), 'held_frames': holds,
        'color_flood_frames': sum(row['color_flood'] for row in rows),
        'frames_with_repeated_red': len(persistent),
        'first': persistent[0] if persistent else None,
        'peak': max(persistent, key=lambda row: row['stable_pixels'], default=None),
        'darkest': max(rows, key=lambda row: row['dark_percent']),
        'last': rows[-1],
        **({'frames': rows} if frames else {}),
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path, nargs='+')
    parser.add_argument('--frames', action='store_true', help='include each frame and rectangle')
    args = parser.parse_args()
    for video in args.video:
        print(json.dumps(analyze(video, frames=args.frames)))
