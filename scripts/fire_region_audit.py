"""Trace the first blocking step for each matched incident window on opened footage only."""

from collections import Counter
import json
from pathlib import Path
import sys

from scripts import fire_region_compare as study
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze

model, assess = study.model, study.assess
REPORT = "6dbe01fb609fab8060b1b2a561bd93268cca934dcc603eb28abb351f4ce31be8"
STAGES = ("no_pair", "no_local", "threshold", "ranking", "existing", "located")


def diagnose(raw, local, current, prediction, labels, recipe):
    """Only after scoring, compare each stage with same-frame annotations."""
    def match(box):
        return assess.matches(box, labels)["iou50"]

    if match(current or prediction):
        return "located"
    if match(prediction):
        return "existing"
    if not any(match(c["box"]) for c in model.proposals(**raw)):
        return "no_pair"
    candidates = [item for item in local if match(item["box"])]
    if not candidates:
        return "no_local"
    if any(model.rank(item, recipe["weights"]) > recipe["cuts"]["learned"] for item in candidates):
        return "ranking"
    return "threshold"


def furthest(frames):
    check(len(frames) > 0)
    return max((x["stage"] for x in frames), key=STAGES.index)


def aggregate(groups):
    return dict(total=len(groups), stages=dict(Counter(furthest(g["frames"]) for g in groups)),
                raw_single=sum(any(f["any_single"] for f in g["frames"]) for g in groups),
                first=dict(Counter(g["frames"][0]["stage"] for g in groups)),
                weak_site_counts=dict(Counter(g["site"] for g in groups if furthest(g["frames"]) != "located")))


def build(root, previous, older, horizon, target):
    report = json.loads(read(target / "区域比较.json", REPORT))
    recipe = json.loads(read(target / "评分方案.json", report["plan"]))
    locked = json.loads(read(target / "区域预测.json", report["prediction"]))
    check(locked["recipe"] == report["plan"] and recipe["cuts"]["enabled"])
    check(report["includes_existing"] and not report["field_evidence"] and not report["acceptance"])
    fitted, proposals, _ = study.extract.sources(root, previous, horizon, target)
    used, meta = study.context(root, fitted)
    _, records = study.extract.load(target, study.INDEX, proposals)
    labels = assess.compare.history_labels(root)
    earlier = study.previous.arms(horizon)["new_limit"]
    baseline = json.loads(read(older / "同日起点复测/原模型/baseline.json", assess.BASELINE))["rows"]
    archive = previous / "切换视野"
    manifest = json.loads(read(archive / "restart.json", assess.REVIEW))
    index = json.loads(read(archive / "index.json", manifest["index"]))

    def marks(key, base):
        outputs = locked["rows"][key]
        check(outputs == model.decisions(records["replay"][key], recipe["cuts"], recipe["weights"]))
        return dict(current=base, new_limit=base or earlier[key]["strict"],
                    calibrated=base or outputs["calibrated"], ranked=base or outputs["ranked"])

    groups = []
    for uid, expected in report["methods"]["ranked"]["attention"]["views"].items():
        series = json.loads((archive / (uid+".json")).read_bytes())
        check(series["id"] == uid and digest(series["rows"]) == index["views"][uid])
        frames = []
        for raw in series["rows"]:
            when = raw["epoch"]
            kind, boxes, key = labels[uid]["frames"][when]
            check(key == raw["sha256"])
            if kind == "unknown":
                continue
            elapsed = when - series["rows"][0]["epoch"]
            check(kind == "smoke" and boxes and 0 <= elapsed <= 60)
            base = raw["temporal"]["box"]
            chosen = marks(key, base)
            candidates = proposals["replay"][key]
            hit = any(assess.matches(b, boxes)["iou50"] for group in candidates.values() for _, b in group)
            stage = diagnose(candidates, records["replay"][key], base, locked["rows"][key]["ranked"],
                             boxes, recipe)
            frames.append(dict(key=key, seconds=elapsed, stamp=when, boxes=boxes, selected=chosen,
                               any_single=hit, stage=stage))
        check(expected["accurate"] == next((f["seconds"] for f in frames if f["stage"] == "located"), None))
        site, date = meta[frames[0]["key"]]
        groups.append(dict(site=site, outside=site not in used, date=date, frames=frames, stage=furthest(frames)))
    groups.sort(key=lambda x: (x["date"], x["site"], x["frames"][0]["stamp"]))
    check(len(groups) == 50 and sum(len(g["frames"]) for g in groups) == 94)
    check(len({g["date"] for g in groups}) == 29)
    smoke = aggregate(groups)
    outside = aggregate([g for g in groups if g["outside"]])
    check(smoke["stages"]["located"] == 14 and outside["stages"]["located"] == 7)
    negative = []
    for key, _, boxes in assess.france.references(root):
        if boxes == []:
            options = marks(key, baseline[key])
            if any(options.values()):
                negative.append(dict(key=key, selected=options))
    for name in ("current", "new_limit", "calibrated", "ranked"):
        check(sum(r["selected"][name] is not None for r in negative) ==
              report["methods"][name]["controls"]["negative"]["response"])
    print(smoke, outside, len(negative))
    return freeze(target / "位置追溯.json", dict(
        report=REPORT, all=smoke, outside=outside, groups=groups, negative=negative,
        acceptance=False, field_evidence=False))


if __name__ == "__main__":
    print(build(*map(Path, sys.argv[1:])))
