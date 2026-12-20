"""Recompute decisions separately for every causal subsample. No mark file is used."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import cv2

from generic_agents import smoke_sequence as sequence
from scripts import fire_stream_camera as camera, fire_stream_policy as policy
from scripts import fire_stream_probe as source
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_archive_clips import read

DUAL = "8d2e562f45327600719343bfceafaf70554beeb8fdfaf8dad9f5df88d7c9560b"
LENGTHS = {"camera": 92, "video": 22, "weather": 20}


def fingerprint(module):
    return sha256(Path(module.__file__).read_bytes()).hexdigest()


def bound(path, token):
    item = json.loads(read(path, token))
    check(all(item[k] is False for k in source.FLAGS))
    return item


def raw_scores(target, part, token):
    folder = target/part
    private_folder(folder)
    index = bound(folder/"index.json", token)
    plan = bound(folder/"plan.json", index["plan"])
    check(plan["part"] == part and plan["bundle"] == source.BUNDLE and plan["code"] == fingerprint(source))
    check(len(index["order"]) == plan["count"] == source.COUNTS[part] and
          set(index["order"]) == index["ids"].keys())
    results = {}
    for key, pin in index["ids"].items():
        record = json.loads(read(folder/(key+".json"), pin))
        results[key] = source.unpack(record, index["plan"], key)
    return results, index["order"]


def timed_camera(french, target, outputs):
    folder = target/"双模型"
    private_folder(folder)
    index = bound(folder/"index.json", DUAL)
    plan = bound(folder/"plan.json", index["plan"])
    check(plan["originals"] == sorted(index["ids"]) == sorted(outputs) and plan["code"] == fingerprint(camera))
    check(plan["detector"] == fingerprint(policy.detector))
    check(plan["primary"] == camera.bench.PRIMARY and plan["secondary"] == camera.bench.SECONDARY)
    for seq in source.opening.french.sequences(french/"法国"):
        seq.identity()
        series = []
        for stamp, key, raw in zip(seq.epochs, seq.hashes, seq.frames(), strict=True):
            packet = json.loads(read(folder/(key+".json"), index["ids"][key]))
            check(packet["key"] == key and packet["plan"] == index["plan"])
            series.append(policy.picture(seq.key, stamp, key, packet["row"], raw, outputs[key]))
        yield seq.key, series


def timed_video(root, previous, outputs):
    for name, meta, items in source.clips.source.exposures(root, previous):
        series = []
        for pair, raw in source.clips.source.frames(root, meta, items):
            if source.clips.usable(name, pair["frame"]):
                key = pair["jpeg"]
                series.append(policy.picture(name, pair["media"], key, pair, raw, outputs[key]))
        yield name, series


def forecast(name, series):
    timeline = policy.Timeline(series)
    settings = {}
    for setting, (step, _) in policy.CLOCKS.items():
        phases = []
        for phase in range(max(step, 1)):
            seen, boosts = timeline.run(setting, phase)
            phases.append(dict(visited=[i for i, _, _ in seen], extra=boosts,
                               alarms=[i for i, alarm, _ in seen if alarm],
                               cues={str(i): boxes for i, _, boxes in seen if any(boxes)}))
        settings[setting] = phases
    return dict(name=name, order=[p.view.observation.frame_id for p in series],
                stamps=[p.stamp for p in series], series=settings, **source.FLAGS)


def weather(outputs, root):
    for name, rows in sorted(source.fog.load(root).items()):
        records = []
        for row in rows:
            key = row["jpeg"]
            weak = policy.weak_boxes(row["primary"], row["box"], row["secondary"], row["secondary_box"])
            heads = policy.prompts(outputs[key])
            # No use of fabricated seconds or of a time-dependent supplement.
            added = policy.extra(heads, weak, row["good"])[:-1]
            records.append(dict(key=key, alarm=row["alarm"], existing=row["existing"],
                                good=row["good"], added=added))
        yield name, dict(name=name, order=[r["key"] for r in records], records=records, **source.FLAGS)


def run(root, previous, french, target, part, token):
    cv2.setNumThreads(1)
    private_folder(target)
    folder = target/("采样-"+part)
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    outputs, order = raw_scores(target, part, token)
    versions = [fingerprint(m) for m in (policy, policy.fixed, policy.detector, sequence, source,
                                         camera, source.clips, source.clips.source, source.fog)]
    plan = freeze(folder/"plan.json", dict(source=token, dual=DUAL if part == "camera" else None,
                                           modules=versions, code=sha256(Path(__file__).read_bytes()).hexdigest(),
                                           settings=policy.CLOCKS, arms=policy.ARMS, **source.FLAGS))
    seen, groups = [], {}
    if part == "weather":
        stream = weather(outputs, root)
    else:
        frames = timed_camera(french, target, outputs) if part == "camera" else timed_video(root, previous, outputs)
        stream = ((k, forecast(k, rows)) for k, rows in frames)
    for name, data in stream:
        check(name not in groups and data["name"] == name)
        seen.extend(data["order"])
        groups[name] = freeze(folder/(name+".json"), dict(plan=plan, **data))
    check(len(groups) == LENGTHS[part])
    check((sorted(seen) if part == "camera" else seen) == order)
    return freeze(folder/"index.json", dict(plan=plan, part=part, groups=groups, **source.FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:5]), *sys.argv[5:]))
