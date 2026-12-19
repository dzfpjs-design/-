"""Rebuild patch features and refit both forests against a sealed run in a separate directory."""
import argparse
import json
from pathlib import Path

import cv2
import sklearn

from scripts import fire_patch_archive as archive, fire_patch_filters as filters, fire_patch_fit as fit
from scripts import fire_patch_compare as compare, fire_ring_replay as replay
from scripts.fire_feature_maps import checked, seal
from scripts.fire_prior_cues import require
from scripts.fire_ring_compare import read


def same_inputs(original, rebuilt):
    """The construction duration varies. Every other field must be identical."""
    def identity(row):
        require(type(row.get("ms")) is int and row["ms"] >= 0)
        return {k: v for k, v in row.items() if k != "ms"}

    for a, b in zip(original, rebuilt, strict=True):
        require(identity(a) == identity(b))


def recheck(root, folder, output, workers, pins):
    require(not (folder == output or folder in output.parents or output in folder.parents))
    cv2.setNumThreads(1)
    opened, parts = replay.setup(root, root / "远景烟羽解码训练-1218")
    records = fit.open_records(folder / "data", opened)
    frozen = read(folder / "frozen.json", pins["frozen"])
    method = read(folder / "method.json", frozen["method"])
    require(method["sklearn"] == sklearn.__version__)
    require(method["history"] == archive.protocol() and method["pins"] == fit.PINS)
    for path in (filters.__file__, fit.__file__):
        checked(Path(path), method["scripts"][Path(path).name])
    archive.build(opened, output / "data", workers)
    for name, rows in records.items():
        rebuilt = json.loads((output / "data" / name / "frames.json").read_bytes())
        same_inputs(rows, rebuilt)
    banks, support = filters.learn(
        parts["train"], lambda i: archive.features(output / "data" / "train", records["train"][i])
    )
    require(support == frozen["templates"])
    require(fit.arrays(output / "kernels.npz", banks) == frozen["kernels"])
    models, checks = {}, {}
    for name in archive.SETS:
        rows = records[name]
        if name in ("train", "valid"):
            reference = frozen["training" if name == "train" else "validation"]
        else:
            previous = read(folder / (name + ".json"), pins[name])
            require(previous["frozen"] == pins["frozen"])
            reference = previous["index"]
        features, index = fit.extract(output, name, rows, banks, workers)
        orig = folder / "features" / name
        new = output / "features" / name
        # Compare every numerical array including all training batches. The new
        # timing records and their independent checksums stay in the new run.
        for start, old, fresh in zip(range(0, len(rows), fit.BATCH), read(orig / "index.json", reference),
                                     read(new / "index.json", index), strict=True):
            prior = read(orig / f"{start}.json", old)
            rebuilt = read(new / f"{start}.json", fresh)
            require(prior["ids"] == rebuilt["ids"] and prior["sha"] == rebuilt["sha"])
            checked(orig / f"{start}.npz", prior["sha"])
        for arm in filters.ARMS:
            policy = frozen["policy"][arm]
            if name == "train":
                classifier, regressor, info = fit.fit(parts[name], features[arm])
                require(info == policy["training"])
                dest = output / (arm + ".npz")
                require(fit.arrays(dest, fit.forest_arrays((classifier, regressor))) == policy["weights"])
                models[arm] = checked(dest, policy["weights"])
            else:
                predictions = compare.reproduce(models[arm], features[arm])
                if name == "valid":
                    require(replay.threshold(predictions, parts[name]) == (policy["limit"], policy["controls"]))
                    expected = policy["validation"]
                else:
                    expected = previous["results"][arm]
                require(compare.identical(predictions, expected))
        checks[name] = dict(frames=len(rows), index=index)
        print(name, "verified", len(rows), flush=True)
    return seal(output / "rechecked.json", dict(pins=pins, checks=checks))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for item in ("root", "folder", "output"):
        cli.add_argument(item, type=Path)
    for item in ("frozen", "timeline", "days"):
        cli.add_argument("--" + item, required=True)
    cli.add_argument("--workers", type=int, default=8)
    args = cli.parse_args()
    pins = dict(frozen=args.frozen, timeline=args.timeline, days=args.days)
    print(recheck(args.root, args.folder.resolve(), args.output.resolve(), args.workers, pins))
