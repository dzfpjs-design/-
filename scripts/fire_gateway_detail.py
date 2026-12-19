"""Paired, offline camera encoding comparison. Never writes to the watch queue."""
import argparse
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from generic_agents.fire_watch_focus import location, review_cue
from generic_agents.instance_live_video_runner import picture
from scripts.fire_bench import PRIMARY, SECONDARY, _read, checksum
from scripts.fire_early_path import aligned
from scripts.fire_prior_cues import checked, require

PROFILES = ('normal', 'quality', 'larger')
LIMIT = 1024 * 1024


def selection(root, sealed_pin, truth_pin):
    from scripts.fire_auxiliary_score import FRAMES, archive
    from PIL import __version__
    folder = root/'连续视频/网关逐帧复核/stills'
    sealed = checked(folder/'sealed.json', sealed_pin)
    plan = checked(folder/'plan.json', sealed['plan'])
    require(plan['source'] == FRAMES and truth_pin == archive.TIMELINE
            and plan['models'] == [PRIMARY, SECONDARY] and plan['pillow'] == __version__)
    truth = checked(root/'告警时刻复核/frames.json', truth_pin)
    by_key = {row['key']: row for row in truth}
    require(len(truth) == len(by_key) == 1887)
    scores = {}
    for name, pin in sorted(sealed['parts'].items()):
        require(Path(name).name == name)
        block = checked(folder/name, pin)
        require(block['plan'] == sealed['plan'])
        for row in block['rows']:
            require(row['key'] not in scores)
            scores[row['key']] = row
    keys = {k for _, k in plan['images']}
    require(len(keys) == len(plan['images']) == 12685 and keys == scores.keys() and by_key.keys() <= keys)
    counts, sample = {}, []
    for filename, key in plan['images']:
        row = by_key.get(key)
        if row and row['truth']:
            cohort = 'marked'
        else:
            cohort = 'before' if row else Path(filename).parts[0]
            if row and row['kind'] != 'pre_onset':
                continue
            require(cohort in ('before', '季节值守', '连续值守对照', '原始时序留出'))
            # Systematic sampling within each existing series, independent of predictions.
            counts[cohort] = counts.get(cohort, -1) + 1
            if counts[cohort] % (10 if row else 20):
                continue
        sample.append((filename, row or {}, scores[key], cohort))
    require(sum(c == 'marked' for _, _, _, c in sample) == 450)
    return plan['provider'], sample


def render(source, mode):
    require(mode in PROFILES)
    if mode != 'normal':
        image = source.copy()
        image.thumbnail((1280, 720) if mode == 'quality' else (1920, 1080))
        stream = BytesIO()
        image.save(stream, format='JPEG', quality=90, optimize=False)
        if 0 < stream.tell() <= LIMIT:
            return stream.getvalue(), False
    return picture(SimpleNamespace(width=source.width, height=source.height, to_image=source.copy)), mode != 'normal'


def inspect(detector, raw, target):
    from generic_agents.fire_inference_worker import _score
    from generic_agents.fire_visibility import inspect_frames
    frames = [(datetime.fromtimestamp(target.get('stamp', 0), timezone.utc), raw)]
    ctx = dict(scope_id='archive', source_id='paired', view_id='still', threshold=.5)
    result, = inspect_frames(_score(detector, frames, ctx), frames)
    require(result['secondary_score'] is not None)
    truth = target.get('truth', [])
    cue = location(result, .5)
    if (not cue and result['category'] == 'weak' and result['visibility'] == 'detail'
            and result.get('observation_issue') in (None, 'single_frame') and not result.get('signal_missing')):
        cue = review_cue(dict(result, threshold=.5))
    return dict(digest=checksum(raw), size=len(raw), cue=bool(cue), located=aligned(cue, truth),
                primary=result['smoke_probability'], secondary=result['secondary_score'],
                box=aligned(result['box'], truth), second_box=aligned(result['secondary_box'], truth),
                alarm=result['alarm'], weak=result['category'] == 'weak')


def measure(detector, source, target, prior, index):
    row = dict(key=prior['key'], group=target.get('group'), t=target.get('t'))
    for i in range(len(PROFILES)):
        mode = PROFILES[(i+index) % len(PROFILES)]
        start = perf_counter()
        raw, fallback = render(source, mode)
        middle = perf_counter()
        out = inspect(detector, raw, target)
        out.update(fallback=fallback, encode_ms=1000*(middle-start), model_ms=1000*(perf_counter()-middle))
        if mode == 'normal':
            require(out['digest'] == prior['jpeg'] and all(
                abs(out[k]-prior[k]) < .0001 for k in ('primary', 'secondary')))
        row[mode] = out
    return row


def run(root, dest, sealed, annotations):
    from PIL import Image
    from generic_agents.fire_compute import load_detector
    from scripts.fire_feature_maps import seal
    provider, sample = selection(root, sealed, annotations)
    detector = load_detector(provider)
    require([detector.primary.digest, detector.secondary.digest] == [PRIMARY, SECONDARY])
    pin = seal(dest/'method.json', dict(source=sealed, labels=annotations, provider=provider,
               keys=[x[2]['key'] for x in sample], script=checksum(Path(__file__).read_bytes())))
    blocks = {}
    for first in range(0, len(sample), 32):
        file = dest/f'pair-{first:04}.json'
        batch = sample[first:first+32]
        if not file.exists():
            rows = []
            for i, (name, target, prior, cohort) in enumerate(batch):
                data = _read(root, dict(file=name, sha256=prior['key']))
                with Image.open(BytesIO(data)) as image:
                    require(0 < image.width*image.height <= 16000000)
                    row = measure(detector, image.convert('RGB'), target, prior, first+i)
                rows.append(dict(row, cohort=cohort))
            seal(file, dict(method=pin, rows=rows))
        blocks[file.name] = checksum(file.read_bytes())
        part = checked(file, blocks[file.name])
        require(part['method'] == pin and [r['key'] for r in part['rows']] == [r[2]['key'] for r in batch])
        print(first+len(batch), '/', len(sample), flush=True)
    print(seal(dest/'index.json', dict(method=pin, blocks=blocks)))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root', type=Path)
    ap.add_argument('dest', type=Path)
    ap.add_argument('--sealed', required=True)
    ap.add_argument('--annotations', required=True)
    run(**vars(ap.parse_args()))
