"""Aggregate locked benchmark outputs and, optionally, replay the ONNX temporal model."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import mean
import time

from scripts.fire_bench import (MODELS, THRESHOLD, _load, _pin, _read, check_manifest,
                                checksum, encode, save)

TEMPORAL_MODEL = '3b8c7a309a68e3b8f2136c391f5894d60a530f9363ca9866d15aa54231281103'
TEMPORAL_CODE = 'e245391917336ba3b99e6415feb07fa506397b709aef78ac7614c9a249cb0dfc'


def replay_inputs(manifest, folder):
    raw = manifest.read_bytes()
    events = check_manifest(json.loads(raw))
    snapshot = json.loads((folder/'results.json').read_bytes())
    protocol = json.loads((folder/'protocol.json').read_bytes())
    expected = _pin()
    if (not snapshot['complete'] or checksum(raw) != snapshot['manifest_sha256']
            or checksum(encode(protocol)) != snapshot['protocol_sha256']
            or not all(protocol[k] == v for k, v in expected.items())
            or set(events) != set(snapshot['events'])):
        raise ValueError('Incomplete or changed benchmark')
    root = manifest.resolve().parent
    for fid, samples in events.items():
        sig = checksum(encode([protocol, samples]))
        if sig != snapshot['events'][fid]:
            raise ValueError('Changed trial')
        preds = _load(root, samples, folder/'events', sig)
        if not preds:
            raise ValueError('Missing model output')
        for row, scores in zip(samples, preds, strict=True):
            yield dict(row, prediction=scores)


def sequence_score(rows, predict):
    """Score each prefix only. Never credit a backdated tube onset."""
    sequences = defaultdict(list)
    scores = []
    for row in rows:
        seq = sequences[row['fire_id'], row['group'], row['view']]
        if seq and row['timestamp'] <= seq[-1]['timestamp']:
            raise ValueError('Non-increasing camera sequence')
        seq.append(row)
        if len(seq) > 20:
            del seq[:-20]
        scores.append(predict(list(seq)))
    return scores


def temporal_predictor(weight_path, image_root):
    if weight_path.stat().st_size != 101932073 or checksum(weight_path.read_bytes()) != TEMPORAL_MODEL:
        raise ValueError('Unverified temporal model')
    from temporal_model.core import Detection, FrameDetections
    from temporal_model.core.onnx_model import OnnxTemporalModel
    from temporal_model.core.protocol import Frame
    import temporal_model.core
    src = Path(temporal_model.core.__file__).parent
    tree = sha256()
    for f in sorted(src.glob('*.py')):
        tree.update(f.name.encode())
        tree.update(sha256(f.read_bytes()).digest())
    if tree.hexdigest() != TEMPORAL_CODE:
        raise ValueError('Unexpected temporal inference code')
    model = OnnxTemporalModel.from_package(weight_path, embedding_cache_size=100)
    images = {}

    def predict(seq):
        frames, detections = [], {}
        if len(seq) == 1:
            images.clear()
        for index, row in enumerate(seq):
            key = row['sha256']
            if key not in images:
                images[key] = _read(image_root, row)
            stamp = datetime.fromtimestamp(row['timestamp'], timezone.utc)
            frames.append(Frame(frame_id=key, timestamp=stamp, image_bytes=images[key]))
            pred = row['prediction']
            score, box = pred['yolo11s'], pred['candidate_box']
            hits = []
            if score >= .1 and box:
                x, y, u, v = box
                if u > x and v > y:
                    hits.append(Detection(class_id=0, cx=(x+u)/2, cy=(y+v)/2,
                                          w=u-x, h=v-y, confidence=score))
            detections[key] = FrameDetections(frame_idx=index, frame_id=key,
                                               timestamp=stamp, detections=hits)
        for key in list(images):
            if key not in detections:
                del images[key]
        output = model.predict(frames, frame_detections=detections)
        return bool(output.is_positive)
    return predict


def _metric(stats, total):
    if not total:
        return None
    p = stats / total
    z = 1.96
    mid = p + z*z/(2*total)
    delta = z*math.sqrt(p*(1-p)/total + z*z/(4*total*total))
    ci = [round(100*v/(1+z*z/total), 2) for v in (mid-delta, mid+delta)]
    return dict(count=stats, total=total, percent=round(100*p, 2), wilson95=ci)


def _summary(data):
    if not data:
        return None
    return dict(mean=round(mean(data), 2), p95=round(sorted(data)[math.ceil(.95*len(data))-1], 2))


def report(rows, model):
    positive, negative = defaultdict(list), defaultdict(list)
    unknown, prealarm, early, boxed = 0, set(), set(), []
    for row in rows:
        score = row['prediction'][model]
        triggered = score if isinstance(score,bool) else score >= THRESHOLD
        fid = row['fire_id']
        if row['truth'] is None:
            unknown += 1
        elif row['truth'] == 1:
            if row['t'] < 0:
                raise ValueError('Impossible onset')
            positive[fid].append((row['t'],triggered))
            if row['t'] <= 60:
                early.add(fid)
            if row.get('bbox'):
                boxed.append(row)
        else:
            negative[fid].append(triggered)
            if triggered and row['t'] < 0:
                prealarm.add(fid)
    hits = {fid:min(t for t, found in samples if found)
            for fid, samples in positive.items() if any(found for _,found in samples)}
    detected_early = {k for k,v in hits.items() if v <= 60}
    return dict(
        positive_events=_metric(len(hits),len(positive)),
        events_with_frame_within_60s=len(early),
        events_hit_within_60s_all=_metric(len(detected_early),len(positive)),
        events_hit_within_60s_eligible=_metric(len(detected_early),len(early)),
        first_hit_s_detected_only=_summary(list(hits.values())),
        negative_clips_with_at_least_one_trigger=_metric(sum(any(v) for v in negative.values()),len(negative)),
        negative_frame_triggers=_metric(sum(sum(v) for v in negative.values()),sum(map(len,negative.values()))),
        positive_frame_triggers=_metric(sum(found for v in positive.values() for _,found in v),
                                      sum(map(len,positive.values()))),
        unknown_frames=unknown, events_hit_without_prealarm=len(set(hits)-prealarm),
        labelled_boxes=len(boxed), false_alarms_per_camera_day=None)


def analyze(rows, names):
    strata=defaultdict(list)
    for row in rows:
        strata[(row['split'],row['label_basis'])].append(row)
    return {split+'_'+basis: {k:report(group,k) for k in names}
            for (split,basis),group in strata.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    parser.add_argument('results',type=Path)
    parser.add_argument('--temporal',type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    rows=list(replay_inputs(args.manifest,args.results))
    names = list(MODELS)
    extra = {}
    if args.temporal:
        predict = temporal_predictor(args.temporal,args.manifest.resolve().parent)
        start=time.perf_counter()
        extra['temporal_sha256']=TEMPORAL_MODEL
        for i,score in enumerate(sequence_score(rows,predict)):
            rows[i]['prediction']['vit_top1']=score
        names.append('vit_top1')
        extra['temporal_prediction_seconds']=round(time.perf_counter()-start, 2)
        save(args.results/'temporal.json', {r['sha256']:r['prediction']['vit_top1'] for r in rows})
    value = dict(analysis=analyze(rows,names), observations=len(rows),
        source=checksum((args.results/'results.json').read_bytes()), **extra,
        dual_wall_ms=_summary([r['prediction']['dual_wall_ms'] for r in rows]),
        third_wall_ms=_summary([r['prediction']['third_wall_ms'] for r in rows]))
    save(args.results/('temporal-report.json' if args.temporal else 'report.json'),value)
    print('Evaluated', len(rows), 'observations')


if __name__ == '__main__':
    main()
