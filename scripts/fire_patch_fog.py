"""Same-camera fog versus stationary control, on previously unseen video clips.

Frame sequence only. The replay interval is nominal and cannot measure arrival
latency, incident recall or a deployment false-alarm rate.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path

import cv2
import numpy as np

from scripts import fire_patch_filters as filters
from scripts import fire_patch_history as history
from scripts import fire_patch_clips as clips
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_patch_fog_source import FROZEN
from scripts.fire_patch_compare import reproduce
from scripts.fire_patch_fit import arrays
from scripts.fire_ring_compare import extra, read
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_prior_cues import require

DECODED = "cd4983e164a6865a69b9e339a07cb8196ce7c2401277f71f7928f3fc17a778bb"


def process(job, banks, method):
    entry, decoded, path, rows = job
    dest = path / "features.json"
    archive = path / "features.npz"
    if not dest.exists():
        memory, values, states = [], {}, []
        for row in rows:
            i = row["i"]
            image = history.decode(checked(path / f"{i}.jpg", row["watch"]), row)
            state, _, maps = history.maps(image, memory)
            memory = (memory + [image])[-10:]
            states.append(state)
            if maps is not None:
                for arm, x in filters.detect(maps, banks).items():
                    if x is not None:
                        values[f"{arm}_{i}"] = x
        seal(
            dest,
            dict(
                decoded=decoded,
                method=method,
                states=states,
                features=arrays(archive, values),
            ),
        )
    frozen = json.loads(dest.read_bytes())
    require(
        frozen["decoded"] == decoded
        and frozen["method"] == method
        and len(frozen["states"]) == len(rows)
    )
    features = checked(archive, frozen["features"])
    with np.load(BytesIO(features), allow_pickle=False) as bundle:
        data = {
            arm: [bundle.get(f"{arm}_{i}") for i in range(len(rows))]
            for arm in filters.ARMS
        }
    return digest(dest.read_bytes()), data


def predict(folder):
    cv2.setNumThreads(1)
    fixed = read(folder / "frozen.json", FROZEN)
    policy = read(folder / "method.json", fixed["method"])
    require(
        policy["history"]["code"]["fire_patch_history.py"]
        == digest(Path(history.__file__).read_bytes())
    )
    checked(Path(filters.__file__), policy["scripts"]["fire_patch_filters.py"])
    method = seal(
        folder / "fog" / "run.json",
        dict(
            frozen=FROZEN,
            decoded=DECODED,
            code={
                Path(k).name: digest(Path(k).read_bytes())
                for k in (__file__, clips.__file__, reproduce.__code__.co_filename)
            },
        ),
    )
    with np.load(
        BytesIO(checked(folder / "kernels.npz", fixed["kernels"])), allow_pickle=False
    ) as packed:
        banks = {arm: packed[arm] for arm in filters.ARMS}
    evidence, samples = [], {arm: [] for arm in filters.ARMS}
    with ThreadPoolExecutor(7) as pool:
        for pin, values in pool.map(
            lambda item: process(item, banks, method), clips.frames(folder, DECODED)
        ):
            evidence.append(pin)
            for arm in samples:
                samples[arm].extend(values[arm])
            print("features", len(evidence), flush=True)
    results = {}
    for arm, series in samples.items():
        payload = checked(folder / (arm + ".npz"), fixed["policy"][arm]["weights"])
        results[arm] = reproduce(payload, series)
    print(
        "predictions",
        seal(
            folder / "fog" / "predictions.json",
            dict(features=evidence, run=method, results=results),
        ),
    )


def count(rows, add=None):
    require(len(rows) == clips.COUNT)
    alerted = []
    present = []
    for i, reading in enumerate(rows):
        if reading["alarm"]:
            alerted.append(i)
        if reading["alarm"] or reading["weak"] or reading["follow"]:
            present.append(i)
    additional = [i for i, new in enumerate(add or []) if new and i not in present]

    def bursts(ids):
        return int(bool(ids)) + sum(new - old > 5 for old, new in zip(ids, ids[1:]))

    return dict(
        frames=len(rows),
        detail=sum(bool(x["good"]) for x in rows),
        alarms=len(alerted),
        alarm_bursts=bursts(alerted),
        original=len(present),
        added=len(additional),
        total=len(present) + len(additional),
        original_bursts=bursts(present),
        bursts=bursts(sorted(present + additional)),
    )


def evaluate(folder, baseline, predictions):
    directory = folder / "fog"
    fixed = read(folder / "frozen.json", FROZEN)
    scores = read(directory / "predictions.json", predictions)
    setup = read(directory / "run.json", scores["run"])
    require(setup["frozen"] == FROZEN and setup["decoded"] == DECODED)
    base = read(directory / "baseline.json", baseline)
    require(base["decoded"] == DECODED)
    cases = []
    cases_seen = set()
    for i, (job, pin, method_pin) in enumerate(
        zip(
            clips.frames(folder, DECODED),
            base["files"],
            scores["features"],
            strict=True,
        )
    ):
        entry, decoded, path, rows = job
        raw = read(path / "baseline.json", pin)
        require(raw["decoded"] == decoded and raw["models"] == [PRIMARY, SECONDARY])
        require([r["watch"] for r in raw["scores"]] == [r["watch"] for r in rows])
        verification = read(path / "features.json", method_pin)
        require(
            verification["decoded"] == decoded
            and verification["method"] == scores["run"]
        )
        ids = {r["watch"] for r in rows}
        require(not ids.intersection(cases_seen))
        cases_seen.update(ids)
        case = dict(
            source=entry["item"],
            unique=len(ids),
            states=Counter(verification["states"]),
            results={},
        )
        for arm in filters.ARMS:
            start = i * clips.COUNT
            stream = scores["results"][arm][start : start + clips.COUNT]
            threshold = fixed["policy"][arm]["limit"]
            additional = [
                bool(extra(b, p, threshold))
                for b, p in zip(raw["scores"], stream, strict=True)
            ]
            case["results"][arm] = count(raw["scores"], additional)
        cases.append(case)
    require(all(len(v) == len(cases) * clips.COUNT for v in scores["results"].values()))
    total = {}
    for kind in ("fog", "control"):
        aggregate = total[kind] = {}
        for arm in filters.ARMS:
            records = [
                case["results"][arm] for case in cases if case["source"]["kind"] == kind
            ]
            aggregate[arm] = dict(sum((Counter(r) for r in records), Counter()))
    result = dict(
        baseline=baseline,
        predictions=predictions,
        unique=len(cases_seen),
        totals=total,
        cases=cases,
        unit="sampled frames per archive clip",
        incident_metrics=None,
    )
    print("summary", seal(directory / "result.json", result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--evaluate", nargs=2, metavar=("BASELINE", "PREDICTIONS"))
    args = parser.parse_args()
    if args.evaluate:
        evaluate(args.folder, *args.evaluate)
    else:
        predict(args.folder)
