"""Reproduce the historical temporal.spread detector from pinned feature arrays only."""
import argparse
from functools import lru_cache
import io
import json
import math
from pathlib import Path

import cv2
import numpy as np
import torch

from scripts import fire_dense_field as field
from scripts import fire_feature_audit as audit
from scripts import fire_feature_maps as maps
from scripts import fire_feature_predict as policy
from scripts.fire_sequence_source import BANDS

PARTS = ("ihvy-n", "chino-n", "sedgwick-n", "signal-n", "near", "coast")
BATCH = 64
LIMIT = policy.LIMITS["temporal"]
TOLERANCE = 1e-5


def model(folder):
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    receipts = json.loads(maps.checked(folder/"replay/frozen.json", audit.LEDGER))
    plan = json.loads(maps.checked(folder/"replay/plan.json", receipts["plan"]))
    code = [maps.digest(Path(mod.__file__).read_bytes()) for mod in (policy, maps, policy.pool, policy.fit)]
    frozen = json.loads((folder/"rank/frozen.json").read_bytes())["temporal"]
    if (plan["code"] != code or plan["primary"] != "temporal.spread"
            or plan["limits"] != policy.LIMITS or plan["weights"] != policy.WEIGHTS
            or frozen["sha"] != policy.WEIGHTS["temporal"] or frozen["calibration"]["threshold"] != LIMIT):
        raise ValueError("历史模型或阈值不符")
    return policy.fit.reload_model(folder/"rank/temporal.pt", frozen["sha"]), receipts


def order(photos, index):
    """Keep the archive's own history assignment. Never infer from later exposures."""
    past = {}
    rows = []
    for frame in photos:
        key = frame["digest"]
        record = index[key]
        if record["key"] != key or key in past:
            raise ValueError("重复或错位原片")
        refs = record["refs"]
        if refs:
            for link, (lo, hi) in zip(refs, BANDS, strict=True):
                prior = past.get(link)
                if (not prior or prior["group"] != frame["group"] or prior["site"] != frame["site"]
                        or not lo <= frame["stamp"]-prior["stamp"] <= hi):
                    raise ValueError("历史引用跨组或时刻不符")
        rows.append(dict(key=key, refs=refs))
        past[key] = frame
    if len(past) != len(index):
        raise ValueError("引用记录数不符")
    return rows


def vectors(folder, records, links):
    @lru_cache(maxsize=32)
    def load(key):
        item = records[key]
        raw = maps.checked(folder/"cache"/(key+".npy"), item["sha"])
        src = np.load(io.BytesIO(raw), allow_pickle=False)
        if item["key"] != key or src.shape != (5+maps.KEEP, maps.COUNT) or src.dtype != np.float16:
            raise ValueError("旧版特征不符")
        return src.astype(np.float32)

    for row in links:
        key = row["key"]
        geo = records[key]["geo"]
        if any(records[k]["geo"] != geo for k in row["refs"]):
            raise ValueError("历史画面几何参数不符")
        features, boxes = policy.pool.select(load(key), [load(k) for k in row["refs"]], geo)
        yield key, features, boxes


def candidate(temporal):
    if temporal is None:
        return None
    score = temporal["score"]
    if not math.isfinite(score):
        raise ValueError("旧版分数无效")
    box = temporal["spread"]
    if len(box) != 4 or not all(0 <= x <= 1 for x in box):
        raise ValueError("旧版框无效")
    return dict(box=box, score=score)


def compare(old, actual):
    if list(actual) != [r["key"] for r in old]:
        raise ValueError("历史样本顺序不符")
    delta_score = delta_box = 0.
    for row in old:
        a, b = row["output"]["temporal"], actual[row["key"]]["temporal"]
        delta_score = max(delta_score, abs(a["score"]-b["score"]))
        delta_box = max(delta_box, max(abs(x-y) for x, y in zip(a["spread"], b["spread"], strict=True)))
        if (candidate(a)["score"] >= LIMIT) != (candidate(b)["score"] >= LIMIT):
            raise ValueError("历史样本过线决定改变")
    old_order = sorted(actual, key={r["key"]:r["output"]["temporal"]["score"] for r in old}.get)
    new_order = sorted(actual, key=lambda k: actual[k]["temporal"]["score"])
    if old_order != new_order or max(delta_score, delta_box) > TOLERANCE:
        raise ValueError(f"历史分数、框或排序变化 {delta_score} {delta_box}")
    return dict(sample=len(old), max_score_error=delta_score, max_box_error=delta_box,
                above=sum(candidate(r["output"]["temporal"])["score"] >= LIMIT for r in old))


def historical(root, part, weights, receipts):
    folder, photos, index, records = field.archive(root, part)
    links = order(photos, index)
    old = json.loads(maps.checked(folder/"replay"/(part+".json"), receipts["files"][part]))
    if old["plan"] != receipts["plan"] or any(
        a["key"] != b["key"] or a["refs"] != b["refs"] or bool(a["refs"]) != bool(b["output"])
        for a, b in zip(links, old["rows"], strict=True)
    ):
        raise ValueError("历史框与原图对应关系不符")
    ready = [r for r in old["rows"] if r["refs"]]
    starts = sorted({0, len(ready)//(2*BATCH)*BATCH, (len(ready)-1)//BATCH*BATCH})
    samples = [row for i in starts for row in ready[i:i+BATCH]]
    scores = policy.score_all(vectors(folder, records, samples), {"temporal": weights})
    return dict(rows=len(links), ready=len(ready), first_indices=starts, **compare(samples, scores))


def check(root, weights, receipts):
    evidence = {}
    for part in ("clear", "watch"):
        evidence[part] = historical(root, part, weights, receipts)
        print(part, evidence[part], flush=True)
    return evidence


def run(root):
    folder = root/"时序特征定位"
    dest = root/field.DIRECTORY/"前版对照"
    weights, receipts = model(folder)
    evidence = check(root, weights, receipts)
    identities = {part:field.identity(root, part) for part in PARTS}
    plan = maps.seal(dest/"plan.json", dict(algorithm="temporal.spread", threshold=LIMIT,
                     model=policy.WEIGHTS["temporal"], archive=audit.LEDGER, baseline=evidence,
                     output="all_scored_spread_boxes",
                     partitions=identities, code=maps.digest(Path(__file__).read_bytes())))
    totals = {}
    for part in PARTS:
        cache, photos, index, records = field.archive(root, part)
        links = order(photos, index)
        path = dest/(part+".json")
        if path.exists():
            saved = json.loads(path.read_bytes())
            rows = saved["rows"]
            if (saved["plan"] != plan or saved["part"] != part
                    or saved["checksum"] != maps.digest(json.dumps(rows, sort_keys=True).encode())
                    or any(a["key"] != b["key"] or a["refs"] != b["refs"]
                           or bool(a["refs"]) != bool(b["prediction"]) for a, b in zip(links, rows, strict=True))):
                raise ValueError("旧版断点已更改")
        else:
            valid = (r for r in links if r["refs"])
            outputs = policy.score_all(vectors(cache, records, valid), {"temporal": weights})
            rows = [dict(**r, prediction=candidate(outputs[r["key"]]["temporal"]) if r["refs"] else None)
                    for r in links]
        checksum = maps.digest(json.dumps(rows, sort_keys=True).encode())
        sha = maps.seal(path, dict(part=part, plan=plan, checksum=checksum, rows=rows))
        totals[part] = dict(sha=sha, frames=len(rows), ready=sum(bool(r["refs"]) for r in rows),
                            passed=sum(bool(r["refs"]) and r["prediction"]["score"] >= LIMIT for r in rows))
        print(part, totals[part], flush=True)
    return maps.seal(dest/"summary.json", dict(plan=plan, parts=totals))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print("summary", run(args.root))
