"""Replay previously opened, public FIRESENSE clips at one fixed sampling phase."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from scripts.fire_gateway_detail import render
from scripts.fire_prior_cues import require
from scripts.fire_bench import PRIMARY, SECONDARY

# FireSense, Zenodo 836749, CC BY 4.0. No original files distributed.
CLIPS = (
    ('固定机位近景-1218/posVideo1.868.avi', 293, 10, 'e82b782e63e7e8ac7223ba134f184b58007a694d11434a55e45a3992dece67d8'),
    ('固定机位近景-1218/posVideo6.875.avi', 258, 10, '94bd37ea4a952fab0d76028c199607d0f42c2b58df312ab53bea5954599e7912'),
    ('连续视频/FIRESENSE/pos/testpos08.824.avi', 363, 15, '32f6a9450e81f106f24b2b9c7feb7a5f50fae6a42b9871282c883b2205e057f2'),
    ('连续视频/FIRESENSE/neg/testneg04.810.avi', 2840, 25, '68260909bd93d1bfe07accf6ef4e90dcad4fd17e96531b956d10ff8df38311cf'),
)


def batches(file, count, fps, digest):
    import cv2
    from PIL import Image
    with file.open('rb') as stream:
        require(sha256(stream.read()).hexdigest() == digest)
    reader = cv2.VideoCapture(str(file))
    try:
        require(reader.isOpened() and reader.get(cv2.CAP_PROP_FPS) == fps)
        group = []
        previous = -fps
        for i in range(count):
            ok, pixels = reader.read()
            require(ok)
            if (i-previous)*4 < fps:
                continue
            previous = i
            source = Image.fromarray(cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB))
            require(source.width <= 1280 and source.height <= 720)
            normal, quality = (render(source, x) for x in ('normal', 'quality'))
            require(not normal[1] and not quality[1] and render(source, 'larger') == quality)
            group.append((i, normal[0], quality[0]))
            if len(group) == 5:
                yield group
                group = []
        require(not reader.read()[0])
        if group:
            yield group
    finally:
        reader.release()


def replay(detector, frames, fps):
    from generic_agents.fire_inference_worker import _score
    from generic_agents.fire_visibility import inspect_frames
    zero = datetime(2000, 1, 1, tzinfo=timezone.utc)
    ctx = dict(scope_id='archive', source_id='paired', view_id='video', threshold=.5)
    out = {}
    for j, mode in enumerate(('normal', 'quality'), 1):
        batch = [(zero+timedelta(seconds=row[0]/fps), row[j]) for row in frames]
        rows = inspect_frames(_score(detector, batch, ctx), batch)
        require(all(r['secondary_score'] is not None for r in rows))
        out[mode] = [dict(i=index[0], size=len(index[j]), alarm=r['alarm'], follow=r['follow_up'],
                          category=r['category'], p=r['smoke_probability'], s=r['secondary_score'])
                     for index, r in zip(frames, rows, strict=True)]
    return out


def run(root, dest, provider):
    from generic_agents.fire_compute import load_detector
    from scripts.fire_feature_maps import seal
    import cv2
    detector = load_detector(provider)
    weights = [detector.primary.digest, detector.secondary.digest]
    require(weights == [PRIMARY, SECONDARY])
    paths = {}
    for name, count, fps, digest in CLIPS:
        file = root/name
        series = [replay(detector, group, fps) for group in batches(file, count, fps, digest)]
        paths[file.stem] = seal(dest/(file.stem+'.json'), dict(digest=digest, weights=weights, fps=fps,
                                groups=series, provider=provider, cv=cv2.__version__))
        print(file.stem, len(series), flush=True)
    print(seal(dest/'clips.json', paths))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--provider', required=True)
    run(**vars(parser.parse_args()))
