"""Recheck two open camera days using exactly the frozen full-frame consensus rule."""

import argparse
from hashlib import sha256
import os
from pathlib import Path

from scripts import fire_restart_consensus as consensus
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

# Chronological order, including the cross-midnight boundary.
QUOKKA = {
    "watch": "4c75073eaf870c3d39b352fdfc66660b77c3052077b3445468d0c43acc3f8e7c",
    "clear": "ae1298acdc966ae8e53674efb70a2dbb2e7ab592fceda6fa0c9861b8a9c2d872",
}
FIELDS = ("digest", "file", "stamp", "size", "group")
PROBE_ROWS = (*range(0, 1440, 120), 1439)


def continuity(rows):
    check(len(rows) == 2880 and len({x["site"] for x in rows}) == 1)
    check(len({x["digest"] for x in rows}) == len(rows))
    check(all(type(x["stamp"]) is int for x in rows))
    check(all(58 <= b["stamp"] - a["stamp"] <= 62 for a, b in zip(rows, rows[1:])))


def join(rows, outputs, cache):
    check(set(outputs) == set(consensus.MODELS))
    check(all(len(s) == len(rows) for s in outputs.values()))
    for i, source in enumerate(rows):
        key = source["digest"]
        check(key not in cache)
        for batch in outputs.values():
            check(
                all(source[k] == batch[i][k] for k in FIELDS),
                "Changed frame correspondence",
            )
            consensus.valid(batch[i]["boxes"])
        cache[key] = {k: v[i]["boxes"] for k, v in outputs.items()}


def verified_decisions(cache, replay, probes):
    check(probes and set(probes) == replay.keys() and replay.keys() <= cache.keys())
    check(
        all(cache[k] == v for k, v in replay.items()),
        "Detector probe does not reproduce cached candidates",
    )
    return {k: consensus.decide(**row) for k, row in cache.items()}


def run(root, out, workers):
    from scripts import fire_canopy as net, fire_canopy_policy as policy
    from scripts import fire_crop_localization as loc
    from scripts.fire_opening_burden import DAYS
    from scripts.fire_bench import _read

    check(1 <= workers <= 3 and DAYS.keys() == QUOKKA.keys())
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    pins = dict(raccoon=DAYS, quokka=QUOKKA)
    groups = {day: loc.read(root, loc.SOURCES[day][1]) for day in QUOKKA}
    continuity([row for day in groups.values() for row in day])
    files, sample = {}, {}
    for day, rows in groups.items():
        check(len(rows) == 1440 and len({a["group"] for a in rows}) == 1)
        folder = (root / loc.SOURCES[day][0]).resolve()
        check(folder.is_relative_to(root))
        for i, row in enumerate(rows):
            key = row["digest"]
            files[key] = (folder, row["file"])
            if i in PROBE_ROWS:
                sample[key] = files[key]

    binding = freeze(
        out / "plan.json",
        dict(
            source=[
                sha256(Path(path).read_bytes()).hexdigest()
                for path in (
                    __file__,
                    consensus.__file__,
                    net.__file__,
                    net.images.runtime.__file__,
                    policy.__file__,
                )
            ],
            versions=dict(
                cv=net.cv2.__version__,
                numpy=net.np.__version__,
                ort=net.ort.__version__,
            ),
            inputs={k: digest(v) for k, v in groups.items()},
            indices=pins,
            models=net.MODELS,
            probes=sorted(sample),
            field_evidence=False,
            acceptance=False,
            training=False,
            verified_no_fire=None,
        ),
    )
    cache = {}
    for day, rows in groups.items():
        # This checks the pinned index, block hashes, current source projection,
        # per-model runtime, weights and preprocessing implementation. No fallback.
        outputs = {
            name: policy.load(root, name, day, index[day])
            for name, index in pins.items()
        }
        join(rows, outputs, cache)
    check(cache.keys() == files.keys() and len(sample) == 26)
    for key, (folder, file) in files.items():
        _read(folder, dict(file=file, sha256=key))
    replay = consensus.infer(out, root / net.HOME / "权重", sample, binding, workers)
    predictions = verified_decisions(cache, replay, sample)
    pin = freeze(out / "predictions.json", predictions)
    return freeze(
        out / "receipt.json",
        dict(
            plan=binding,
            predictions=pin,
            frames=len(predictions),
            probes=len(replay),
            field_evidence=False,
            acceptance=False,
            verified_no_fire=None,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    print(run(args.root.resolve(), args.out, args.workers))
