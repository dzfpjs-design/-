"""Offline transfer of the pinned smoke models to unadjudicated seasonal camera archives."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
import io
import json
from pathlib import Path

import numpy as np
from scripts import fire_feature_maps as maps
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_plume_inputs import partition
from scripts.fire_sequence_source import BANDS

ARCHIVE = "b2f7d558d0629d974aadae084f47d8934d98a6affda95ba46d67a2c951c86c5d"
RECIPE = "2e6b5ca71b15412b2a0f08d89f4a24130490143ba02b91081f28a96fc09d415c"
FROZEN = "0946cb3a88d42b16745adc173b9088a16882f0a75886e910498198349d31e5ca"


def sequence(group):
    """Use exactly the ORB-verified links, including their near-to-far order."""
    if group["excluded"] or group["split"] not in ("development", "external"):
        raise ValueError("Unexpected source group")
    name = group["key"] + "@" + group["start"]
    frames, links, targets = [], [], []
    for i, row in enumerate(group["rows"]):
        # Only intervals within one sequence are meaningful. No UTC offset inferred.
        stamp = int((datetime.fromisoformat(row["clock"])-datetime(1970, 1, 1)).total_seconds())
        if i and (stamp <= frames[-1]["stamp"] or stamp-frames[0]["stamp"] != row["elapsed"]):
            raise ValueError("Frame order changed")
        if row["truth"] is not None:
            raise ValueError("Unexpected annotation")
        refs = []
        if "history_indices" in row:
            targets.append(i)
            for j, (lo, hi) in zip(row["history_indices"], BANDS, strict=True):
                if type(j) is not int or not 0 <= j < i or not lo <= stamp-frames[j]["stamp"] <= hi:
                    raise ValueError("Invalid historical reference")
                refs.append(frames[j]["digest"])
        frames.append(dict(group=name, site=group["site"], stamp=stamp, file=row["file"],
                           digest=row["sha256"], size=[1280, 720]))
        links.append(dict(key=row["sha256"], refs=refs))
    if targets != group["target_indices"] or not targets:
        raise ValueError("Target list changed")
    return frames, links


def inputs(base):
    manifest = json.loads(maps.checked(base/"manifest.json", ARCHIVE))
    frames, refs, split = [], [], {}
    for group in manifest["groups"]:
        seq, links = sequence(group)
        frames.extend(seq)
        refs.extend(links)
        split[seq[0]["group"]] = group["split"]
    if len(split) != len(manifest["groups"]) or len(partition(frames)) != len(split):
        raise ValueError("Duplicate source sequence")
    for row in frames:
        maps.checked(base/row["file"], row["digest"])
    return frames, refs, split


def plan(dest, models, frames, refs, split):
    recipe = json.loads(maps.checked(models/"recipe.json", RECIPE))
    frozen = maps.checked(models/"rank/frozen.json", FROZEN)
    links = maps.seal(dest/"refs.json", refs)
    pin = maps.seal(dest/"inputs.json", dict(
        input=ARCHIVE, graph=recipe["graph"], channels=recipe["channels"], recipe=RECIPE,
        frames=frames, refs=links, split=split, models=[PRIMARY, SECONDARY],
        frozen=maps.digest(frozen), source=maps.digest(Path(__file__).read_bytes()),
        temporal_output="spread", truth=None, field_evidence=False))
    return recipe, pin


def observe(pair, data, frame):
    result = pair.analyze(data, captured_at=datetime.fromtimestamp(frame["stamp"], tz=timezone.utc),
                          scope_id=ARCHIVE, source_id=frame["group"], view_id=frame["site"])
    if result["secondary_score"] is None:
        raise ValueError("Missing secondary detector")
    return dict(base=result["follow_up_box"], issue=result["observation_issue"],
                score=result["smoke_probability"], aux=result["secondary_score"],
                box=result["box"], aux_box=result["secondary_box"], alarm=result["alarm"],
                follow_up=result["follow_up"])


def capture(base, dest, frames, recipe, pin):
    from generic_agents.fire_compute import load_detector
    pair = load_detector("cpu")
    if [pair.primary.digest, pair.secondary.digest] != [PRIMARY, SECONDARY]:
        raise ValueError("Reference weights changed")
    graph, channels = maps.export()
    if maps.digest(graph) != recipe["graph"] or channels != recipe["channels"]:
        raise ValueError("Feature extractor changed")
    maps.init(graph, channels)
    rows = []
    # Single-thread feature export overlaps a sequential detector using up to three CPU threads.
    with ThreadPoolExecutor(max_workers=1) as worker:
        for index, seq in enumerate(partition(frames)):
            path = dest/"checkpoints"/f"{index:03d}.json"
            record = None
            if path.exists():
                cache = json.loads(path.read_bytes())
                if (cache["pin"] != pin or cache["digest"] != maps.digest(json.dumps(
                        cache["rows"], sort_keys=True, allow_nan=False).encode())):
                    raise ValueError("Corrupt detector checkpoint")
                record = cache["rows"]
            tasks = [worker.submit(maps.extract, (base, r, dest/"cache", pin)) for r in seq]
            if record is None:
                record = [observe(pair, maps.checked(base/r["file"], r["digest"]), r) for r in seq]
            for row, job, item in zip(seq, tasks, record, strict=True):
                feature = job.result()
                if (feature["key"] != row["digest"] or feature["recipe"] != pin
                        or item.get("record", feature) != feature):
                    raise ValueError("Mismatched checkpoint or feature")
                rows.append(dict(item, record=feature))
            saved = rows[-len(seq):]
            digest = maps.digest(json.dumps(saved, sort_keys=True, allow_nan=False).encode())
            maps.seal(path, dict(pin=pin, digest=digest, rows=saved))
            print("captured", index+1, len(rows), flush=True)
    return maps.seal(dest/"reference.json", dict(plan=pin, rows=rows))


def vectors(dest, frames, refs, reference, pin):
    from scripts import fire_feature_contrast as pool

    @lru_cache(maxsize=12)
    def fetch(key, digest):
        content = maps.checked(dest/"cache"/(key+".npy"), digest)
        array = np.load(io.BytesIO(content), allow_pickle=False)
        if array.shape != (5+maps.KEEP, maps.COUNT) or array.dtype != np.float16:
            raise ValueError("Incorrect feature geometry")
        return array.astype(np.float32)

    previous = {}
    for frame, links, row in zip(frames, refs, reference, strict=True):
        key = frame["digest"]
        rec = row["record"]
        if rec["key"] != key or links["key"] != key or rec["recipe"] != pin:
            raise ValueError("Out-of-order feature")
        if links["refs"]:
            history = []
            for prior, (lo, hi) in zip(links["refs"], BANDS, strict=True):
                old, sha = previous[prior]
                if old["group"] != frame["group"] or not lo <= frame["stamp"]-old["stamp"] <= hi:
                    raise ValueError("Foreign or future reference")
                history.append(fetch(prior, sha))
            data, coords = pool.select(fetch(key, rec["sha"]), history, rec["geo"])
            yield key, data, coords
        previous[key] = frame, rec["sha"]


def report(frames, rows, split):
    from scripts.fire_feature_audit import at
    by_group = defaultdict(list)
    by_split = defaultdict(list)
    for frame, result in zip(frames, rows, strict=True):
        if frame["digest"] != result["key"] or bool(result["refs"]) != bool(result["output"]):
            raise ValueError("Unmatched prediction")
        prior = result["base"] is not None
        temporal = at(result, "temporal", "spread") is not None
        ready = bool(result["refs"])
        flags = dict(frames=1, ready=int(ready), baseline_all=int(prior), alarm_all=int(result["alarm"]),
                     issues=int(bool(result["issue"])), baseline=int(ready and prior),
                     temporal=int(ready and temporal), combined=int(ready and (prior or temporal)),
                     additional=int(ready and temporal and not prior))
        by_group[frame["group"]].append(flags)
        by_split[split[frame["group"]]].append(flags)

    def totals(values):
        return {key: {k: sum(item[k] for item in seq) for k in seq[0]} for key, seq in values.items()}

    return dict(groups=totals(by_group), splits=totals(by_split), truth=None, field_evidence=False)


def predict(dest, models, frames, refs, split, pin):
    import cv2
    import torch
    from scripts import fire_feature_predict as policy
    cv2.setNumThreads(1)
    torch.set_num_interop_threads(1)
    raw = (dest/"reference.json").read_bytes()
    reference = json.loads(raw)
    if reference["plan"] != pin:
        raise ValueError("Different reference experiment")
    frozen = policy.ensemble(models)
    scores = policy.score_all(vectors(dest, frames, refs, reference["rows"], pin),
                              {"temporal": frozen["temporal"]})
    rows = [dict(**link, output=scores.get(link["key"]), base=item["base"], issue=item["issue"],
                 alarm=item["alarm"]) for link, item in zip(refs, reference["rows"], strict=True)]
    summary = report(frames, rows, split)
    digest = maps.seal(dest/"predictions.json", dict(input=ARCHIVE, source=maps.digest(raw), rows=rows,
                       weights=policy.WEIGHTS, limits=policy.LIMITS, style="spread"))
    return maps.seal(dest/"report.json", dict(predictions=digest, **summary))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("phase", choices=("capture", "predict"))
    cli.add_argument("base", type=Path)
    cli.add_argument("models", type=Path)
    cli.add_argument("dest", type=Path)
    args = cli.parse_args()
    frames, refs, split = inputs(args.base)
    recipe, pin = plan(args.dest, args.models, frames, refs, split)
    if args.phase == "capture":
        print("capture", capture(args.base, args.dest, frames, recipe, pin))
    else:
        print("predict", predict(args.dest, args.models, frames, refs, split, pin))
