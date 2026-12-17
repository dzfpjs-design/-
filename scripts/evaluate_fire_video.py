"""Offline test on the HPWREN Henderson Fire summary and original HTML index.

Use locally authorized files only. No calls to cameras, APIs, event stores or models
outside this process. Never treat playback seconds as capture time.
"""
import argparse
from datetime import datetime, timezone
from hashlib import file_digest
import json
from pathlib import Path
import re
from time import perf_counter

from generic_agents.smoke_detector import SmokeDetector


def capture_times(index):
    stamps = sorted(set(re.findall(r'(\d{10})_(?:-|\+|%2B)\d+\.jpg', index, re.I)))
    if len(stamps) != 81 or stamps[40] != '1792097118':
        raise ValueError('Expected the complete Henderson Fire image index')
    return [datetime.fromtimestamp(int(s), timezone.utc) for s in stamps]


def evaluate(video, index):
    import cv2
    with video.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != 'ea9f0d92f0adf353904a1fd3672f990ef2fa4d7186322c281515956e837dabb3':
            raise ValueError('Unexpected clip')
    times = capture_times(index.read_text())
    detector = SmokeDetector.from_env()
    stream = cv2.VideoCapture(str(video))
    rows = []
    started = perf_counter()
    try:
        for i, stamp in enumerate(times):
            ok, image = stream.read()
            if not ok or image.shape[:2] != (2048, 3072):
                raise ValueError('Expected a complete camera frame')
            if i % 2:
                continue
            scaled = cv2.resize(image, (1080, 720), interpolation=cv2.INTER_AREA)
            success, jpeg = cv2.imencode('.jpg', scaled, [cv2.IMWRITE_JPEG_QUALITY, 72])
            if not success:
                raise ValueError('Could not encode camera frame')
            result = detector.analyze(jpeg.tobytes(), captured_at=stamp,
                scope_id='archive', source_id='hpwren', view_id='buff-s', threshold=.5)
            rows.append(dict(index=i, at=stamp.isoformat(), **result))
        if stream.read()[0]:
            raise ValueError('Extra camera frames')
    finally:
        stream.release()
    return dict(elapsed=round(perf_counter()-started, 3), frames=rows,
                alarm_count=sum(r['alarm'] for r in rows),
                added_review_count=sum(r['follow_up'] and not r['alarm'] for r in rows),
                first_alarm=next((r['at'] for r in rows if r['alarm']), None))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video', type=Path)
    parser.add_argument('index', type=Path)
    arguments = parser.parse_args()
    print(json.dumps(evaluate(arguments.video, arguments.index), ensure_ascii=False, allow_nan=False))
