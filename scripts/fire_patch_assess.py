"""Compare box correction, review demand, and transfer to unseen station codes."""

import json
import os
from pathlib import Path
import sys

from scripts import fire_patch_infer as infer, fire_region_audit as audit, fire_region_review as review
from scripts import fire_horizon_follow as history
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

assess = review.assess


def windows(rows, supplement):
    clips = []
    for g in rows:
        frames = []
        for r in g["frames"]:
            box = r["selected"]["current"] or supplement[r["key"]]
            frames.append(dict(time=r["seconds"], decision=review.locate(box, r["boxes"])))
        small = max(infer.train.data.pair.area(b) for b in g["frames"][0]["boxes"]) <= .001
        clips.append(dict(frames=frames, outside=g["outside"], small=small))
    return {k: review.measures(sub, ("decision",))["decision"] for k, sub in
            (("all", clips), ("small", [r for r in clips if r["small"]]),
             ("outside", [r for r in clips if r["outside"]]))}


def compare(root, previous, original, horizon, older, target, pin, *, consensus=False):
    prior = json.loads(read(older / "区域比较.json", audit.REPORT))
    packet = json.loads(read(older / "位置追溯.json", review.ceiling.DETAIL))
    check(packet["report"] == audit.REPORT and not packet["field_evidence"] and not packet["acceptance"])
    baseline = original / "同日起点复测"
    current = json.loads(read(baseline / "原模型/baseline.json", assess.BASELINE))["rows"]
    reference = history.arms(horizon)["new_limit"]
    old, _ = assess.choices(baseline)
    days = history.cost.observations(root, baseline, old)
    check(len(days) == 2880)
    if consensus:
        from scripts import fire_patch_verify as verify
        check(pin == verify.INDEX)
        shared = verify.agreed(target)
        methods = {level: {k: r[level] for k, r in shared.items()} for level in ("pair", "triple")}
        filename = "同区复核.json"
    else:
        methods = {"current": dict.fromkeys(reference),
                   "new_limit": {k: v["strict"] for k, v in reference.items()}}
        for name, forecast in infer.forecasts(target, pin):
            for level in ("strict", "review"):
                for source in ("before", "box"):
                    methods["_".join((name, level, source))] = infer.select(forecast, level, source)
        filename = "专项对照.json"
    report = {}
    for name, boxes in methods.items():
        check(boxes.keys() == reference.keys())
        combined = {k: dict(v, strict=boxes[k]) for k, v in reference.items()}
        summary, groups = assess.windows(root, previous, combined)
        minute = {t: info["arms"]["plus_strict"] for t, info in summary.items()}
        demand, extras = history.compare.timeline(days, combined)
        abroad = assess.external(root, combined, current)
        check(abroad.pop("unknown") == 12)
        photos = {k: v["arms"]["plus_strict"] for k, v in abroad.items()}
        detail = windows(packet["groups"], boxes)
        first = audit.study.first_report([g for g in groups if not g["control"]])
        check(detail["all"]["accurate"] == minute["all"]["iou50"] and
              detail["outside"]["accurate"] == minute["new_site"]["iou50"] and
              detail["all"]["first_correct"] == first["first_correct"] and
              detail["small"]["total"] == 34 and detail["outside"]["total"] == 33)
        if name in ("current", "new_limit"):
            base = prior["methods"][name]
            check(minute == base["minute"] and demand["strict"] == base["day"] and photos == base["controls"])
        report[name] = dict(minute=minute, detail=detail, photos=photos, day=demand["strict"],
                            added_periods=extras, first=first)
        print(name, detail["all"]["accurate"], detail["all"]["first_correct"], detail["small"]["accurate"],
              detail["outside"]["accurate"], photos["marked"]["iou50"], photos["negative"]["response"],
              demand["strict"]["frames"], demand["strict"]["periods"], flush=True)
    return freeze(target / filename, dict(
        prediction=pin, assessment=review.ceiling.DETAIL, reference=audit.REPORT, report=report,
        independent_incidents=None, field_evidence=False, acceptance=False, deploy=False))


if __name__ == "__main__":
    os.umask(0o077)
    check(sys.argv[8:] in ([], ["consensus"]))
    print(compare(*map(Path, sys.argv[1:7]), sys.argv[7], consensus=len(sys.argv) == 9))
