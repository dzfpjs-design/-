"""Count extra operator reviews in contiguous archived camera imagery, never false alarms."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_sage_watch as watch
from scripts import fire_sage_region_score as policies
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_crop_localization import episodes


def summarize(rows, mode):
    candidates = []
    for observed, prediction in rows:
        base = bool(observed["dual"])
        check(not observed["alarm"] or base)
        suggested = policies.predict(prediction["scores"], mode)
        candidates.append(
            dict(
                group=observed["group"],
                stamp=observed["stamp"],
                reported=bool(base or suggested),
                base=base,
                key=prediction["key"],
            )
        )
    spans = episodes(candidates)
    additional = [r for r in candidates if not r["base"] and r["reported"]]
    return dict(
        frames=len(rows),
        paired=sum(p["paired"] for _, p in rows),
        tiles=sum(bool(p["box"]) for _, p in rows),
        original=sum(r["base"] for r in candidates),
        total=sum(r["reported"] for r in candidates),
        added=len(additional),
        spans=len(spans),
        new_spans=sum(not r["had_base"] for r in spans),
        added_keys=[r["key"] for r in additional],
    )


def evaluate(root, folder):
    pairs = watch.inputs(root)
    plan = watch.plan(pairs)
    index = json.loads((folder / "index.json").read_bytes())
    check(watch.regions.read(folder / "plan.json", index["job"]) == plan)
    batches = [pairs[i : i + watch.BLOCK] for i in range(0, len(pairs), watch.BLOCK)]
    check(len(index["blocks"]) == len(batches))
    predictions = []
    for i, (group, expected) in enumerate(zip(batches, index["blocks"], strict=True)):
        rows = watch.load(folder, i, index["job"], group)
        check(rows and digest(rows) == expected)
        predictions.extend(rows)
    archives = []
    for part in watch.PARTS:
        data = watch.sources.read(root, watch.sources.SOURCES[part][2])
        archives.extend(data["records"])
    entries = []
    for (_, now, _), forecast, old in zip(pairs, predictions, archives, strict=True):
        check(
            now["digest"] == forecast["key"] == old["key"]
            and now["stamp"] == old["stamp"]
            and now["group"] == old["group"],
            "Reordered camera sequence",
        )
        entries.append((old, forecast))
    return dict(
        index=digest(index),
        source=sha256(Path(__file__).read_bytes()).hexdigest(),
        policy=sha256(Path(policies.__file__).read_bytes()).hexdigest(),
        acceptance=False,
        field_evidence=False,
        false_alarm_rate=None,
        results={name: summarize(entries, name) for name in policies.MODES},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    result = evaluate(**vars(args))
    print(freeze(args.folder / "workload.json", result))
