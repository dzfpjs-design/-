"""Learn an offline temporal position ranker. No loading of executable model objects."""
import argparse
from collections import Counter, defaultdict
from math import isfinite
from pathlib import Path

import numpy as np

from scripts import fire_subspace_replay as replay
from scripts.fire_feature_maps import digest, manifest, seal
from scripts.fire_onset import require
from scripts.fire_stream_gaps import iou

PRIMARY = "21bd72deb784e0b54a1607b70003da08ef98c0f3c6bf9a2c361f05cbaf3a4c30"
CITE = "bbbd0680b3215ac542243fda0cc41f9b6c6354766cae34f11ad93b0cc58aa353"
METHODS = ("mean", "adaptive")
WIDTH = 57


def stream(root, out, part):
    declared = (out/"cite", CITE) if part == "cite" else (out/"primary", PRIMARY)
    yield from replay.read(root, *declared, part)


def isolation(root):
    """Training, threshold calibration and evaluation cannot share a photo or archive day."""
    seen, days = set(), set()
    for parts in (("train",), ("learn", "ridge"), ("valid","timeline","fresh","extra","watch","clear"), ("cite",)):
        images, periods = set(), set()
        for part in parts:
            for _,rows in replay.panels(root,part):
                for r in rows:
                    images.add(r["digest"])
                    if part != "cite":
                        periods.add(r["stamp"]//86400)
                        periods.add(r["group"].split("_")[0])
        require(not images.intersection(seen) and not periods.intersection(days),
                "Training, calibration or evaluation overlap")
        seen.update(images)
        days.update(periods)


def matrix(features):
    x = np.asarray(features,dtype=np.float64)
    require(x.ndim==2 and x.shape[1]==WIDTH and np.isfinite(x).all(), "Invalid feature table")
    return x


def fitting_rows(root, out):
    truth = {r["digest"]:r for r in manifest(root,"train",labels=True)}
    features = {m:[] for m in METHODS}
    stats = Counter()
    for group, rows in stream(root,out,"train"):
        for row in rows:
            y = truth.pop(row["key"])
            require(y["group"]==group and y["stamp"]==row["stamp"] and y["split"]=="train",
                    "Changed fitting row")
            positive = bool(y["target"] and y["box"])
            if not (positive or (not y["target"] and not y["box"] and y["t"] < -300)):
                continue
            stats["labelled" if positive else "prior"] += 1
            if row["state"]!="available":
                continue
            stats["used_labelled" if positive else "used_prior"] += 1
            for method in METHODS:
                for item in row["outputs"][method]["choices"]:
                    quality = iou(item["box"],y["box"]) if positive else 0.
                    # Continuous supervision for imperfect boxes. Do not use date or camera as inputs.
                    weight = (2. if positive and y["t"]<=60 else 1.) * (1.+15*quality)
                    features[method].append((item["features"],quality,weight))
                    stats[method+"_aligned"] += int(quality>=.5)
    require(not truth and stats["labelled"]==419, "Wrong training inventory")
    return features, stats


def fit(samples):
    import sklearn
    from sklearn.ensemble import HistGradientBoostingRegressor
    require(sklearn.__version__=="1.7.2", "Use the pinned training environment")
    features, target, weight = zip(*samples,strict=True)
    x = matrix(features)
    model = HistGradientBoostingRegressor(learning_rate=.07, max_iter=90, min_samples_leaf=18,
                max_leaf_nodes=11, l2_regularization=1., max_bins=127, early_stopping=False, random_state=47)
    model.fit(x,np.asarray(target),sample_weight=np.asarray(weight))
    # Persist only the numerical split rules. Verify that they reproduce all training predictions.
    trees = []
    for (part,) in model._predictors:
        tree = []
        for n in part.nodes:
            require(not n["is_categorical"], "Unsupported categorical split")
            tree.append([float(n["value"])] if n["is_leaf"] else
                        [int(n["feature_idx"]),float(n["num_threshold"]),int(n["left"]),int(n["right"])])
        trees.append(tree)
    frozen = dict(base=float(model._baseline_prediction.item()), trees=trees)
    require(np.allclose(predict(frozen,x), model.predict(x),rtol=0,atol=1.e-10), "Different fitted scores")
    return frozen


def predict(model, x):
    require(isfinite(model["base"]) and 1 <= len(model["trees"]) <= 90, "Invalid model")
    x = matrix(x)
    scores = np.full(len(x),model["base"], dtype=np.float64)
    ids = np.arange(len(x))
    for tree in model["trees"]:
        require(1 <= len(tree) <= 21, "Invalid tree size")
        active = {0:ids}
        for i, rule in enumerate(tree):
            require(i in active, "Disconnected node")
            subset = active.pop(i)
            if len(rule)==1:
                require(isfinite(rule[0]), "Invalid prediction")
                scores[subset] += rule[0]
            else:
                col, value, left, right = rule
                require(type(col) is int and 0 <= col < WIDTH and isfinite(value) and
                        type(left) is int and type(right) is int and left != right and
                        all(i < n < len(tree) and n not in active for n in (left,right)), "Invalid split")
                mask = x[subset,col] <= value
                active[left], active[right] = subset[mask], subset[~mask]
        require(not active, "Incomplete tree")
    return scores


def select(batch, method, model):
    candidates = [r["outputs"].get(method,{}).get("choices",[]) for r in batch]
    features = [candidate["features"] for items in candidates for candidate in items]
    scores = predict(model,features) if features else []
    offset = 0
    for row, items in zip(batch,candidates,strict=True):
        result = None
        if items:
            values = scores[offset:offset+len(items)]
            idx = int(np.argmax(values))
            result = dict(score=float(values[idx]), box=items[idx]["box"])
        row[method] = result
        offset += len(items)
    require(offset == len(scores), "Unconsumed scores")


def projected(root,out,part,models):
    """No thresholds, labels, onset times or future features enter a prediction."""
    groups = defaultdict(list)
    for group, batch in stream(root,out,part):
        for method in METHODS:
            select(batch,method,models[method])
        for row in batch:
            row.pop("outputs")
            groups[group].append(row)
    return dict(groups)


def limits(values):
    """Preserve two operating points, without inspecting either evaluation panel."""
    require(len(values)>=2 and all(isfinite(v) for v in values), "Insufficient calibration")
    ordered = sorted(values,reverse=True)
    return dict(strict=ordered[0], review=ordered[1])


def run(root,out):
    isolation(root)
    samples, stats = fitting_rows(root,out)
    models = {m:fit(samples[m]) for m in METHODS}
    del samples
    code = digest(Path(__file__).read_bytes())
    model_pin = seal(out/"model.json",dict(primary=PRIMARY,models=models,training=stats,code=code))
    calibration = {k:projected(root,out,k,models) for k in ("learn","ridge")}
    rows = [row for part in calibration.values() for batch in part.values() for row in batch]
    require(len(rows)==1080,"Incorrect calibration inventory")
    bounds = {m:limits([row[m]["score"] for row in rows if row[m]]) for m in METHODS}
    pin = seal(out/"calibration.json",dict(model=model_pin, rows=calibration,bounds=bounds))
    print("locked", pin, flush=True)
    predictions = {}
    for part in ("valid","timeline","fresh","extra","watch","clear","cite"):
        groups = projected(root,out,part,models)
        predictions[part]=seal(out/(part+".json"),dict(calibration=pin,part=part,groups=groups))
        print(part,sum(map(len,groups.values())),flush=True)
    return seal(out/"results.json",dict(primary=PRIMARY, cite=CITE, calibration=pin,
                code=code, predictions=predictions))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    print(run(args.root,args.out),flush=True)
