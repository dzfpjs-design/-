"""Fit on training sites, freeze on validation sites and replay the two fixed alternatives."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import sklearn
from sklearn.ensemble import ExtraTreesClassifier, ExtraTreesRegressor

from scripts import fire_patch_archive as archive
from scripts import fire_patch_filters as filters
from scripts import fire_ring_replay as replay
from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_prior_cues import require

PINS = {
    "train": "dc953aecc0be1f0008a95dba11b93669e323942a2e97439bd1544d18656d9de8",
    "valid": "b0cc6260a59af54b3e74d2005cd4e4a9b86fd596afa0a9b2d185970a339a016c",
    "timeline": "58262223d1f89cc97185b1201b0f98ef0e5ee0dfa789f31b820bfa9b5241a064",
    "days": "ae0073809d49fe1b394e5593dc9a9fbb181677c4302859950f6725b8ae668fab",
}
BATCH = 64


def open_records(data, opened):
    require(json.loads((data / "source.json").read_bytes()) == archive.protocol())
    result = {}
    for name, pin in PINS.items():
        records = json.loads(checked(data / name / "frames.json", pin))
        archive.verify(opened[name][1], records)
        result[name] = records
    return result


def arrays(dest, values):
    payload = BytesIO()
    np.savez_compressed(payload, **values)
    return store(dest, payload.getvalue())


def extract(folder, name, records, banks, workers):
    path = folder / "features" / name
    outputs = {arm: [] for arm in filters.ARMS}
    shards = []

    def score(item):
        image = archive.features(folder / "data" / name, item)
        if image is None:
            return None, 0
        start = perf_counter()
        answer = filters.detect(image, banks)
        return answer, round(1000 * (perf_counter() - start), 3)

    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(records), BATCH):
            items = records[start : start + BATCH]
            summary = path / f"{start}.json"
            bundle = path / f"{start}.npz"
            if not summary.exists():
                values, costs = {}, []
                for j, (scores, ms) in enumerate(pool.map(score, items)):
                    costs.append(ms)
                    if scores is not None:
                        for arm, value in scores.items():
                            if value is not None:
                                values[f"{arm}_{j}"] = value
                seal(
                    summary,
                    dict(
                        sha=arrays(bundle, values),
                        costs=costs,
                        ids=[r["watch"] for r in items],
                    ),
                )
            part = json.loads(summary.read_bytes())
            require(part["ids"] == [r["watch"] for r in items])
            shards.append(digest(summary.read_bytes()))
            with np.load(
                BytesIO(checked(bundle, part["sha"])), allow_pickle=False
            ) as buf:
                for j in range(len(items)):
                    for arm, series in outputs.items():
                        key = f"{arm}_{j}"
                        series.append(buf[key] if key in buf else None)
            if start % (BATCH * 8) == 0:
                print(name, start + len(items), "/", len(records), flush=True)
    return outputs, seal(path / "index.json", shards)


def fit(labels, samples):
    negative, positive, weights, regions = [], [], [], []
    before = replay.background(labels)
    for i, (row, points) in enumerate(zip(labels, samples, strict=True)):
        if not row["target"] or points is None:
            continue
        if i in before:
            negative.append(points[:, 2:])
        elif row["box"]:
            require(row["t"] >= 0)
            good, targets = replay.targets(points, row["box"])
            if good.any():
                positive.append(points[good, 2:])
                regions.append(targets[good])
                weights.extend(
                    [(4 if row["t"] <= 60 else 1) / good.sum()] * int(good.sum())
                )
    require(len(positive) > 10 and len(negative) > 10)
    x, y = np.vstack(positive), np.vstack(negative)
    require(x.shape[1] == y.shape[1])
    # Same tree budget, loss and frame weights in both arms. Never use x/y coordinates or IDs.
    opts = dict(
        n_estimators=128,
        max_depth=18,
        min_samples_leaf=3,
        random_state=filters.SEED,
        n_jobs=6,
        max_features=0.4,
    )
    rank = ExtraTreesClassifier(**opts)
    regress = ExtraTreesRegressor(**opts)
    w = np.asarray(weights)
    rank.fit(
        np.vstack((x, y)),
        np.r_[np.ones(len(x)), np.zeros(len(y))],
        sample_weight=np.r_[w * len(y) / w.sum() * 0.25, np.ones(len(y))],
    )
    regress.fit(x, np.vstack(regions), sample_weight=w)
    info = dict(
        positive_frames=len(positive),
        negative_frames=len(negative),
        positive=len(x),
        negative=len(y),
    )
    return rank, regress, info


def forest_arrays(pair):
    """Numerical tree parameters only. No executable payload in the frozen archive."""
    result = {}
    for stage, model in zip(("rank", "regress"), pair, strict=True):
        for i, tree in enumerate(model.estimators_):
            node = tree.tree_
            result[f"{stage}_{i}"] = np.column_stack(
                (
                    node.children_left,
                    node.children_right,
                    node.feature,
                    node.threshold,
                    node.value.reshape(node.node_count, -1),
                )
            )
    return result


def proposals(pair, samples):
    present = [s for s in samples if s is not None]
    if not present:
        return [None] * len(samples)
    joined = np.vstack(present)
    rank, regress = pair
    probs = rank.predict_proba(joined[:, 2:])[:, 1]
    offset, winners = 0, []
    for points in present:
        k = int(np.argmax(probs[offset : offset + len(points)]))
        winners.append(offset + k)
        offset += len(points)
    relative = regress.predict(joined[winners, 2:])
    result = []
    it = iter(zip(winners, relative, strict=True))
    for s in samples:
        if s is None:
            result.append(None)
            continue
        j, rel = next(it)
        anchor = joined[j]
        center = anchor[:2] + anchor[2:4] * rel[:2]
        half = anchor[2:4] * np.exp(rel[2:]) * 0.5
        box = np.clip(np.r_[center - half, center + half], 0, 1)
        require(np.isfinite(box).all() and np.all(box[2:] > box[:2]))
        result.append(
            dict(
                score=round(float(probs[j]), 7),
                box=box.tolist(),
                raw_center=anchor[:2].tolist(),
                scale=int(anchor[6]),
            )
        )
    return result


def launch(root, folder, workers):
    cv2.setNumThreads(1)
    opened, parts = replay.setup(root, root / "远景烟羽解码训练-1218")
    records = open_records(folder / "data", opened)
    method = seal(
        folder / "method.json",
        dict(
            history=archive.protocol(),
            pins=PINS,
            sklearn=sklearn.__version__,
            scripts={
                Path(f).name: digest(Path(f).read_bytes())
                for f in (filters.__file__, __file__)
            },
        ),
    )
    banks, support = filters.learn(
        parts["train"],
        lambda i: archive.features(folder / "data" / "train", records["train"][i]),
    )
    bank_pin = arrays(folder / "kernels.npz", banks)
    print("Templates", support, bank_pin, flush=True)
    training, train_pin = extract(folder, "train", records["train"], banks, workers)
    valid, valid_pin = extract(folder, "valid", records["valid"], banks, workers)
    policy, models = {}, {}
    for arm in filters.ARMS:
        clf, reg, info = fit(parts["train"], training[arm])
        models[arm] = (clf, reg)
        weights = arrays(folder / (arm + ".npz"), forest_arrays(models[arm]))
        forecasts = proposals(models[arm], valid[arm])
        limit, n = replay.threshold(forecasts, parts["valid"])
        policy[arm] = dict(
            limit=limit,
            controls=n,
            training=info,
            weights=weights,
            validation=forecasts,
        )
        print(arm, info, "calibration", n, limit, flush=True)
    frozen = seal(
        folder / "frozen.json",
        dict(
            method=method,
            templates=support,
            kernels=bank_pin,
            training=train_pin,
            validation=valid_pin,
            policy=policy,
        ),
    )
    print("Frozen", frozen, flush=True)
    for name in ("timeline", "days"):
        samples, pin = extract(folder, name, records[name], banks, workers)
        results = {arm: proposals(models[arm], samples[arm]) for arm in filters.ARMS}
        print(
            name,
            seal(
                folder / (name + ".json"),
                dict(frozen=frozen, index=pin, results=results),
            ),
            flush=True,
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("research", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--workers", default=8, type=int)
    args = cli.parse_args()
    launch(args.research, args.output, args.workers)
