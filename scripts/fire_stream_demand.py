"""Single-camera replay. Primary alarms never depend on the optional localizer."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns

import cv2
import torch

from scripts import fire_stream_assess as assess
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

replay = assess.replay
policy = replay.policy
source = replay.source
FORECAST = "abafa26ff42d57af0230c753f668f2b1cab93419f1db50983ff1d083a49551bc"


def on_demand(decision, raw, local):
    box = decision["follow_up_box"]
    if decision["alarm"] or decision["follow_up"]:
        return "base", box
    if decision["observation_issue"] in ("low_detail", "stale", "frozen", "auxiliary_unavailable"):
        return "skip", None
    locations = policy.weak_boxes(decision["smoke_probability"], decision["box"],
                                  decision["secondary_score"], decision["secondary_box"])
    if not locations:
        return "skip", None
    try:
        current = policy.prompts(local.predict(raw))[1]
    except (KeyError, ValueError, RuntimeError, OSError, TypeError):
        return "unavailable", None
    return "called", list(current) if policy.aligned(current, locations) else None


def process(seq, primary, local):
    primary._history.clear()
    rows = []
    for stamp, key, raw in zip(seq.epochs, seq.hashes, seq.frames(), strict=True):
        start = perf_counter_ns()
        result = primary.analyze(raw, captured_at=datetime.fromtimestamp(stamp, timezone.utc),
                                 scope_id="replay", source_id=seq.key, view_id=seq.key)
        end = perf_counter_ns()
        check(result["secondary_score"] is not None)
        status, final = on_demand(result, raw, local)
        finished = perf_counter_ns()
        rows.append(dict(key=key, alarm=result["alarm"], base=result["follow_up_box"], final=final,
                         status=status, base_ns=end-start, total_ns=finished-start))
    return rows


def run(root, french, station, target):
    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    private_folder(target)
    path = target/"按需补查"
    path.mkdir(mode=0o700, exist_ok=True)
    private_folder(path)
    groups = assess.load(target, "camera", FORECAST)
    cfg = json.loads((Path.home()/".config/generic-agents/smoke-runtime.json").read_bytes())
    bench = replay.camera.bench
    primary = bench.SmokeDetector(cfg["GA_SMOKE_PRIMARY_ONNX"], cfg["GA_SMOKE_SECONDARY_ONNX"],
                                  primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)
    local = source.local.Local(station/"离线复核", source.BUNDLE, root/source.local.core.net.HOME/"权重",
                               root/"SmokeyNet/smokeynet.onnx")
    plan = freeze(path/"plan.json", dict(primary=bench.PRIMARY, secondary=bench.SECONDARY,
                  policy=replay.fingerprint(policy), detector=replay.fingerprint(policy.detector),
                  source=FORECAST, bundle=source.BUNDLE, code=replay.fingerprint(sys.modules[__name__]),
                  **source.FLAGS))
    ids = {}
    for seq in source.opening.french.sequences(french/"法国"):
        file = path/(seq.key+".json")
        check(not file.is_symlink())
        if not file.exists():
            rows = process(seq, primary, local)
            freeze(file, dict(rows=rows, plan=plan, binding=digest([plan, rows])))
        saved = source.safe(file)
        rows = saved["rows"]
        check(saved["plan"] == plan and saved["binding"] == digest([plan, rows]))
        check([r["key"] for r in rows] == groups[seq.key]["order"])
        ids[seq.key] = digest(saved)
        if len(ids) % 20 == 0:
            print(len(ids), flush=True)
    check(ids.keys() == groups.keys())
    return freeze(path/"index.json", dict(plan=plan, ids=ids, **source.FLAGS))


def results(target, token):
    folder = target/"按需补查"
    index = replay.bound(folder/"index.json", token)
    plan = replay.bound(folder/"plan.json", index["plan"])
    check(plan["source"] == FORECAST and plan["code"] == replay.fingerprint(sys.modules[__name__]))
    groups = assess.load(target, "camera", FORECAST)
    stats = []
    for name, pin in index["ids"].items():
        record = json.loads(read(folder/(name+".json"), pin))
        check(record["plan"] == index["plan"])
        group = groups[name]
        original = group["series"]["full"][0]
        _, calls, cues = assess.unpack(group, original)
        for i, (key, row) in enumerate(zip(group["order"], record["rows"], strict=True)):
            boxes = cues.get(i, [None]*len(policy.ARMS))
            check(key == row["key"] and row["alarm"] == (i in calls) and row["base"] == boxes[0])
            stats.append(dict(**row, same=row["final"] == boxes[policy.ARMS.index("joint")]))
    check(len(stats) == source.COUNTS["camera"] and index["ids"].keys() == groups.keys())
    return stats


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
