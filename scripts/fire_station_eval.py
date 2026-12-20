"""Compare held-out work queues and causal threshold decisions without changing live alarms."""

from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

from scripts import fire_patch_assess as audit, fire_patch_verify as previous_model
from scripts import fire_station_train as fit, fire_region_compare as region
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

assess = audit.assess
PREVIOUS = "c965c88c53a9e26e8b7b45b86d9a973db73d7b709706cc33a4db7a5a20bbbccc"


def route(target, patches, token):
    folder = target / "多站重训"
    manifest = json.loads(read(folder/"predictions.json", token))
    index = json.loads(read(folder/"index.json", manifest["index"]))
    setup = json.loads(read(folder/"plan.json", index["plan"]))
    check(setup["folds"] == fit.FOLDS and setup["code"] == sha256(Path(fit.__file__).read_bytes()).hexdigest())
    check(not any(item[k] for item in (setup, manifest, index)
                  for k in ("field_evidence", "acceptance", "deploy")))
    check(index["methods"].keys() == manifest["methods"].keys() ==
          {"contrast", "rank", "contrast_extra", "rank_extra"})
    prior = dict(audit.infer.forecasts(patches, previous_model.INDEX))["contrast"]
    forecasts = {"prior": prior}
    for name, pin in manifest["methods"].items():
        item = json.loads(read(folder/(name+".json"), pin))
        check(item["source"] == manifest["index"] and item["name"] == name and
              item["cuts"] == index["methods"][name]["cuts"] and item["rows"].keys() == prior["rows"].keys())
        check(not item["field_evidence"] and not item["acceptance"] and not item["deploy"])
        forecasts[name] = item
    return forecasts


def queue(forecast, labels, current, count):
    """Post-hoc ranking for a completed batch only. Never remove a primary prompt."""
    check(0 < count <= len(labels) and labels.keys() == current.keys())
    available = [(v["score"], k, v["before"]) for k, v in forecast.items()
                 if k in labels and labels[k] is not None and not current[k] and v]
    check(len(available) >= count and all(math.isfinite(x[0]) for x in available))
    rows = []
    for _, k, box in sorted(available, key=lambda r: (-r[0], r[1]))[:count]:
        match = assess.matches(box, labels[k])["iou50"]
        category = "correct" if match else "off_target" if labels[k] else "clear"
        rows.append(dict(key=k, category=category, box=box))
    return dict(count=count, rows=rows, **{k: sum(r["category"] == k for r in rows)
                                         for k in ("correct", "off_target", "clear")})


def evaluate(root, previous, original, horizon, older, patches, target, token):
    choices = route(target, patches, token)
    old = json.loads(read(patches / "专项对照.json", PREVIOUS))
    check(old["prediction"] == previous_model.INDEX and not old["deploy"] and not old["field_evidence"])
    packet = json.loads(read(older/"位置追溯.json", audit.review.ceiling.DETAIL))
    folder = original/"同日起点复测"
    current = json.loads(read(folder / "原模型/baseline.json", assess.BASELINE))["rows"]
    ref = audit.history.arms(horizon)["new_limit"]
    parts, _ = assess.choices(folder)
    days = audit.history.cost.observations(root, folder, parts)
    labels = {k: boxes for k, _, boxes in assess.france.references(root)}
    check(len(labels) == 1230 and sum(v is not None for v in labels.values()) == 1218)
    fixed, metrics = {}, {}
    for name, pred in choices.items():
        fixed[name] = {str(n): queue(pred["rows"], labels, current, n) for n in (12, 25, 48)}
        check(ref.keys() == pred["rows"].keys())
        for level in ("strict", "review"):
            boxes = audit.infer.select(pred, level, "before")
            answers = {k: dict(v, strict=boxes[k]) for k, v in ref.items()}
            summary, groups = assess.windows(root, previous, answers)
            minute = {t: info["arms"]["plus_strict"] for t, info in summary.items()}
            demand, extras = audit.history.compare.timeline(days, answers)
            foreign = assess.external(root, answers, current)
            check(foreign.pop("unknown") == 12)
            photos = {k: v["arms"]["plus_strict"] for k, v in foreign.items()}
            detail = audit.windows(packet["groups"], boxes)
            first = region.first_report([g for g in groups if not g["control"]])
            check(detail["all"]["accurate"] == minute["all"]["iou50"] and
                  detail["outside"]["accurate"] == minute["new_site"]["iou50"] and
                  detail["all"]["first_correct"] == first["first_correct"])
            tag = name + "_" + level
            metrics[tag] = dict(minute=minute, detail=detail, photos=photos, day=demand["strict"],
                                added_periods=extras, first=first)
            if name == "prior":
                check(json.loads(json.dumps(metrics[tag])) == old["report"]["contrast_"+level+"_before"])
            print(tag, detail["all"]["accurate"], detail["all"]["first_correct"], detail["small"]["accurate"],
                  detail["outside"]["accurate"], photos["marked"]["iou50"], photos["negative"]["response"],
                  demand["strict"]["frames"], demand["strict"]["periods"],
                  fixed[name]["25"]["correct"], fixed[name]["25"]["clear"], flush=True)
    return freeze(target/"多站复测.json", dict(
        prior=PREVIOUS, forecasts=token, report=metrics, ranked=fixed, independent_incidents=None,
        field_evidence=False, acceptance=False, deploy=False,
        analysis=sha256(Path(__file__).read_bytes()).hexdigest()))


if __name__ == "__main__":
    os.umask(0o077)
    print(evaluate(*map(Path, sys.argv[1:8]), sys.argv[8]))
