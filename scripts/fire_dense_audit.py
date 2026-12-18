"""Paired, baseline-first review of sealed archives. No fitting, inference, or gap filling."""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path

from scripts import fire_dense_field as field, fire_feature_maps as maps, fire_feature_audit as old
from scripts import fire_season_transfer as transfer, fire_season_prior as prior
from scripts.fire_season_archive import ZONE
from scripts.fire_crop_localization import episodes

FIXED = field.SHIFT + field.INCIDENT
MODES = ("base", "temporal", "dense")
INPUTS = "460d0959f97b2fac96a87d23c01ee0217225281b8ed5a9f93eaf32afddafeaf4"
AUDIT = "6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463"
ASSESSMENT = "9e7e87b6cf36a8770ee0a6baa339ad2c87759b9a618837f4859b0216fd2c0d2f"


def source_pins(home):
    names = ["烟羽中心/choice.json", "烟羽中心/selection.json", "烟羽中心/fit/20.pt",
             "固定机位/双模型/plan.json", "前版对照/summary.json", "前版对照/plan.json",
             "境外特征/reference.json", "境外特征/predictions.json", "境外特征/report.json"]
    names += [f"烟羽中心/{part}.json" for part in (*field.OLD, *FIXED, "external")]
    names += [f"{sub}/{part}.json" for sub in ("固定机位/双模型", "前版对照") for part in FIXED]
    return {name: maps.digest((home/name).read_bytes()) for name in names}


def candidate(row, link, threshold):
    pred = row["prediction"]
    if (row["key"] != link["key"] or row["refs"] != link["refs"]
            or (pred is None) != (not link["refs"])):
        raise ValueError("帧、历史引用或候选缺失")
    if pred is None:
        return None
    if not math.isfinite(pred["score"]) or not old_box(pred["box"]):
        raise ValueError("候选无效")
    return pred["box"] if pred["score"] >= threshold else None


def old_box(box):
    return (isinstance(box, (list, tuple)) and len(box) == 4
            and 0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)


def paired(base, temporal, dense):
    return {"base": base, "temporal": base or temporal, "dense": base or dense}


def timestamp(stamp):
    return datetime.fromtimestamp(stamp, ZONE).isoformat()


def watch(rows):
    times = [r["stamp"] for r in rows]
    if not times or len(set(times)) != len(times) or times != sorted(times):
        raise ValueError("相机采样时刻不符")
    gaps = [dict(before=timestamp(a), after=timestamp(b), seconds=b-a, missing=b//60-a//60-1)
            for a, b in zip(times, times[1:]) if b//60-a//60 > 1]
    output = dict(first=timestamp(times[0]), last=timestamp(times[-1]), frames=len(rows),
                  missing=sum(g["missing"] for g in gaps), gaps=gaps)
    for mode in MODES:
        spans = episodes([dict(r, reported=r[mode]) for r in rows])
        for s in spans:
            s.update(start_local=timestamp(s["start"]), end_local=timestamp(s["end"]),
                     elapsed_seconds=s["end"]-s["start"])
        hits = [r["stamp"] for r in rows if r[mode]]
        output[mode] = dict(frames=len(hits), timestamps=hits, episodes=spans, count=len(spans),
                            longest_seconds=max((s["elapsed_seconds"] for s in spans), default=None))
    return output


def run(root):
    home = root/field.DIRECTORY
    pins = source_pins(home)
    if maps.digest(json.dumps(pins, sort_keys=True).encode()) != INPUTS:
        raise ValueError("已封存输入更改")

    def read(name):
        return json.loads(maps.checked(home/name, pins[name]))

    choice = read("烟羽中心/choice.json")
    summary = read("前版对照/summary.json")
    previous = read("前版对照/plan.json")
    if (choice["plan"] != pins["烟羽中心/selection.json"] or choice["model"] != pins["烟羽中心/fit/20.pt"]
            or summary["plan"] != pins["前版对照/plan.json"] or previous["threshold"] != prior.LIMIT):
        raise ValueError("模型选择有变")
    original = root/"时序特征定位"
    audit = json.loads(maps.checked(original/"audit.json", AUDIT))
    if audit["ledger"] != old.LEDGER:
        raise ValueError("历史核对账本不符")
    measured = {key: [] for key in MODES}
    daily = {}
    foreign = read("境外特征/predictions.json")
    ref = read("境外特征/reference.json")
    ext_report = read("境外特征/report.json")
    if (foreign["source"] != pins["境外特征/reference.json"] or foreign["input"] != transfer.ARCHIVE
            or ext_report["predictions"] != pins["境外特征/predictions.json"]
            or foreign["limits"]["temporal"] != prior.LIMIT):
        raise ValueError("境外账本不符")
    outside = {"development": [], "external": []}
    for part in (*field.OLD, *FIXED, "external"):
        folder, photos, index, _ = field.archive(root, part)
        links = prior.order(photos, index)
        dense = read("烟羽中心/"+part+".json")
        sig = field.identity(root, part)
        if (dense["selection"] != pins["烟羽中心/choice.json"] or dense["source"] != sig
                or dense["check"] != maps.digest(json.dumps(dense["rows"], sort_keys=True).encode())):
            raise ValueError("密集预测索引不符")
        if part in field.OLD:
            reference = [r for r in audit["rows"] if r["part"] == part]
        elif part in FIXED:
            current = read("固定机位/双模型/"+part+".json")
            previous_file = "前版对照/"+part+".json"
            prev = read(previous_file)
            if (current["plan"] != pins["固定机位/双模型/plan.json"] or prev["plan"] != summary["plan"]
                    or previous["partitions"][part] != sig or prev["part"] != part
                    or summary["parts"][part]["sha"] != pins[previous_file]):
                raise ValueError("相机档案不符")
            reference = [dict(r, temporal=candidate(p, link, prior.LIMIT))
                         for r, p, link in zip(current["rows"], prev["rows"], links, strict=True)]
        else:
            inputs = json.loads(maps.checked(folder/"inputs.json", ref["plan"]))
            if inputs["frames"] != photos:
                raise ValueError("境外拍摄时刻不符")
            reference = foreign["rows"]
        rows = []
        for photo, link, row, pred in zip(photos, links, reference, dense["rows"], strict=True):
            if row["key"] != photo["digest"] or row.get("refs", link["refs"]) != link["refs"]:
                raise ValueError("对照错位")
            new = candidate(pred, link, choice["limit"])
            temporal = old.at(row, "temporal") if part == "external" else row["temporal"]
            decisions = paired(row["base"], temporal, new)
            if part in field.OLD:
                if row["stamp"] != photo["stamp"] or row["group"] != photo["group"]:
                    raise ValueError("历史帧时刻或分组不符")
                for mode in MODES:
                    measured[mode].append(dict(row, reported=decisions[mode]))
            elif part == "external":
                item = ref["rows"][len(rows)]
                if (item["record"]["key"] != row["key"] or item["base"] != row["base"]
                        or bool(row["output"]) != bool(link["refs"])):
                    raise ValueError("境外基线不符")
                if link["refs"]:
                    outside[inputs["split"][photo["group"]]].append(decisions)
            rows.append(dict(stamp=photo["stamp"], group=photo["group"], **decisions))
        if part in FIXED:
            daily[part] = watch(rows)
    historical = {mode: old.measure(v) for mode, v in measured.items()}
    metrics = json.loads(maps.checked(original/"assessment.json", ASSESSMENT))["metrics"]
    if (len(measured["base"]) != 4767 or historical["base"] != metrics["base"]
            or historical["temporal"] != metrics["temporal_spread"]):
        raise ValueError("历史复算不一致")
    external = {}
    for split, values in outside.items():
        counts = {mode: sum(bool(r[mode]) for r in values) for mode in MODES}
        prev = ext_report["splits"][split]
        if (len(values), counts["base"], counts["temporal"]) != (
                prev["ready"], prev["baseline"], prev["combined"]):
            raise ValueError("境外汇总与原账本不一致")
        external[split] = dict(frames=len(values), **counts)
    return dict(sources=pins, old_audit=AUDIT, old_assessment=ASSESSMENT,
                temporal_threshold=prior.LIMIT, dense_threshold=choice["limit"], episode_gap=300,
                historical=historical, fixed=daily, external=external, external_truth=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    print(maps.seal(args.root/field.DIRECTORY/"对照汇总.json", run(args.root)))
