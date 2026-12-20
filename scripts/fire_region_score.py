"""Paired audit of workload on open development data only. Never infer ground truth from silence."""

from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_region_burden as burden, fire_region_audit as audit
from scripts import fire_horizon_follow as hist, fire_still_assess as assess
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze


def paired(square, wide):
    check(square.keys() == wide.keys() and
          all(type(v) is bool for x in (square, wide) for v in x.values()))
    a, b = [{k for k in x if x[k]} for x in (square, wide)]
    return dict(total=len(square), square=len(a), wide=len(b), retained=len(a & b),
                gains=len(b - a), losses=len(a - b), neither=len(square) - len(a | b))


def shifts(labels, current, days, square, wide, mode):
    """Compare the delivered answer, including a pre-existing detection on the same image."""
    keys = {d["key"] for d in days}
    check(len(keys) == len(days) and not keys.intersection(labels) and labels.keys() == current.keys())
    check(wide.keys() == keys | labels.keys() and wide.keys() <= square.keys())
    out = []
    for pred in (square, wide):
        groups = dict(marked={}, negative={}, day={})
        for k, boxes in labels.items():
            if boxes is None:
                continue
            box = current[k] or pred[k][mode]
            if boxes:
                groups["marked"][k] = bool(assess.matches(box, boxes)["iou50"])
            else:
                groups["negative"][k] = box is not None
        for row in days:
            k = row["key"]
            groups["day"][k] = bool(row["base"] or pred[k][mode])
        out.append(groups)
    return {tag: paired(out[0][tag], out[1][tag]) for tag in out[0]}


TRACE = "d2bbe875f3203aae025ff0750974f28ac21147a792a1b9eef12a6881a4e1bfcb"


def pending(view, samples, reference, decisions, inspect):
    """Keep the stricter supplement immediate. A weaker proposal only initiates a revisit."""
    frames = []
    for sample in samples:
        k = sample["key"]
        weak = decisions[k]["ranked"]
        frames.append(dict(view=view, key=k, stamp=sample["stamp"], current=sample["base"],
                           strong=reference[k]["strict"], localized=weak is not None, weak=weak))
    return hist.recheck(frames, inspect)


def revisit(root, previous, horizon, target, days, reference, square, forecasts, pin):
    """Compare identical strict and follow-up policies. No synthetic positive on a missed revisit."""
    history = json.loads(read(horizon / "复看记录.json", TRACE))
    check(history["inputs"] == hist.FOUR and not history["acceptance"] and not history["field_evidence"])
    check(history["fixed"] == sha256(Path(hist.fixed.__file__).read_bytes()).hexdigest())
    check(history["code"] == sha256(Path(hist.__file__).read_bytes()).hexdigest())
    paths = assess.replay.inputs(root, previous)
    names = {k: v for tag in ("reset", "clear", "watch") for k, v in paths[tag].items()}
    check(len(names) == 3088 and len(days) == 2880)
    wide = json.loads(read(target / "宽幅对照.json", burden.REPORT))
    first = json.loads(read(target / "宽幅预测.json", wide["prediction"]))["rows"]
    check(first.keys() == paths["reset"].keys() and not first.keys() & forecasts.keys())

    @lru_cache(maxsize=4)
    def camera(view, key, timestamp):
        tick = datetime.fromtimestamp(timestamp, timezone.utc)
        obs = hist.SmokeFrame("research", view, view, key, tick, 0.0)
        return hist.fixed.camera_view(obs, hist._decode(read(root / names[key], key)))

    def inspect(f):
        return camera(f["view"], f["key"], f["stamp"])

    outputs = {}
    for method, proposals in (("square", square), ("wide", first | forecasts)):
        traces = {v: pending(v, samples, reference, proposals, inspect)
                  for v, samples in history["rows"].items()}
        watches = []
        for group in sorted({d["group"] for d in days}):
            sequence = sorted((d for d in days if d["group"] == group), key=lambda d: d["stamp"])
            watches.extend(pending(group, sequence, reference, proposals, inspect))
        outputs[method] = dict(clips=traces, days=watches)
    record = freeze(target / "弱提示复看.json", dict(
        history=TRACE, square=audit.REPORT, transfer=burden.REPORT, prediction=pin, outputs=outputs,
        field_evidence=False, acceptance=False))
    results = {}
    for method, outcome in outputs.items():
        clips, watch = outcome["clips"], outcome["days"]
        samples = [r for frames in clips.values() for r in frames]
        check(len(samples) == 208 and len(watch) == 2880)
        answers = {s["key"]: dict(reference[s["key"]], strict=s["box"]) for s in samples + watch}
        check(answers.keys() == names.keys())
        metrics, groups = assess.windows(root, previous, answers)
        periods, _ = hist.compare.timeline(days, answers)
        smoke = [r for g in groups if not g["control"] for r in clips[g["id"]]]
        results[method] = dict(
            minute={k: v["arms"]["plus_strict"] for k, v in metrics.items()},
            first=audit.study.first_report([g for g in groups if not g["control"]]),
            smoke=hist.summarize(smoke), days=hist.summarize(watch), workload=periods["strict"])
    return dict(pin=record, results=results)


def evaluate(root, previous, older, horizon, target, token):
    forecasts, pin = burden.decisions(root, previous, target, token)
    summary = json.loads(read(target / "区域比较.json", audit.REPORT))
    square = json.loads(read(target / "区域预测.json", summary["prediction"]))
    check(summary["includes_existing"] and square["recipe"] == summary["plan"])
    reference = hist.arms(horizon)["new_limit"]
    original = older / "同日起点复测"
    old, _ = assess.choices(original)
    days = hist.cost.observations(root, original, old)
    current = json.loads(read(original / "原模型/baseline.json", assess.BASELINE))["rows"]
    labels = {k: v for k, _, v in assess.france.references(root)}
    check(len(days) == 2880 and len(labels) == 1230)
    methods = {}
    for mode in burden.study.model.METHODS:
        answers = {k: dict(reference[k], strict=v[mode]) for k, v in forecasts.items()}
        abroad = assess.external(root, answers, current)
        check(abroad.pop("unknown") == 12)
        controls = {k: v["arms"]["plus_strict"] for k, v in abroad.items()}
        periods, extra = hist.compare.timeline(days, answers)
        day = periods["strict"]
        check(len(extra) == day["new_periods"])
        delta = shifts(labels, current, days, square["rows"], forecasts, mode)
        for tag, method in (("square", summary["methods"][mode]), ("wide", dict(controls=controls, day=day))):
            check(delta["marked"][tag] == method["controls"]["marked"]["iou50"])
            check(delta["negative"][tag] == method["controls"]["negative"]["response"])
            check(delta["day"][tag] == method["day"]["frames"])
        methods[mode] = dict(controls=controls, day=day, added_periods=extra, paired=delta)
        print(mode, controls["marked"]["iou50"], controls["negative"]["response"],
              day["frames"], day["periods"], day["new_periods"], flush=True)
    followup = revisit(root, previous, horizon, target, days, reference, square["rows"], forecasts, pin)
    return freeze(target / "宽幅负担比较.json", dict(
        followup=followup,
        prediction=pin, source=token, square=audit.REPORT, transfer=burden.REPORT,
        methods=methods, unknown_excluded=12, continuous_labels=None, includes_existing=True,
        acceptance=False, field_evidence=False, independent_incidents=None,
        measurement=sha256(Path(__file__).read_bytes()).hexdigest()))


FACTOR = "3b7b31cd09afac2a201f7fa712020894080741a8d33c14f8ad57b40facc6217e"


def controls(root, previous, older, horizon, target, workers):
    """Hold both extra preprocessing settings fixed for the complete external photo collection."""
    from scripts import fire_region_factor as f

    check(1 <= workers <= 16)
    f.cv2.setNumThreads(1)
    f.torch.set_num_threads(2)
    prior = json.loads(read(target / "分辨率对照.json", FACTOR))
    check(prior["reference"] == burden.REPORT and not prior["acceptance"] and not prior["field_evidence"])
    directory = target / "分辨率对照"
    files = f.wide.replay.inputs(root, previous)["france"]
    folder = target / "分辨率照片"
    folder.mkdir(mode=0o700, exist_ok=True)
    f.private_folder(folder)
    batches = {}
    for name in f.MISSING:
        before = json.loads(read(directory / (name + ".json"), prior["results"][name]["prediction"]))
        index = json.loads(read(directory / name / "index.json", before["index"]))
        plan = json.loads(read(directory / name / "plan.json", index["plan"]))
        check(plan["source"][0] == sha256(Path(f.__file__).read_bytes()).hexdigest())
        check(plan["models"] == {k: list(v) for k, v in f.wide.net.MODELS.items()})
        check(not set(plan["keys"]).intersection(files))
        check(plan["calibration"] == before["recipe"] and len(files) == 1230)
        recipe = json.loads(read(target / "评分方案.json", before["recipe"]))
        check(recipe["code"] == sha256(Path(burden.study.model.__file__).read_bytes()).hexdigest())
        records, pin = f.capture(root, folder, files, dict(plan, keys=sorted(files), factor=FACTOR), workers, name)
        active = {k: r for k, r in records.items() if f.transfer.model.proposals(**r["outputs"])}
        results = f.transfer.score(root, horizon, files, active, recipe)
        rows = {k: results[k]["ranked"] if k in results else None for k in records}
        receipt = freeze(folder / (name + ".json"), dict(rows=rows, index=pin, recipe=before["recipe"]))
        batches[name] = rows, receipt
    baseline = json.loads(read(older / "同日起点复测/原模型/baseline.json", assess.BASELINE))["rows"]
    reference = hist.arms(horizon)["new_limit"]
    report = {}
    for name, (rows, receipt) in batches.items():
        choices = {k: dict(reference[k], strict=v) for k, v in rows.items()}
        summary = assess.external(root, choices, baseline)
        check(summary.pop("unknown") == 12)
        result = {k: v["arms"]["plus_strict"] for k, v in summary.items()}
        report[name] = dict(controls=result, prediction=receipt)
        print(name, result["marked"]["iou50"], result["negative"]["response"], flush=True)
    return freeze(target / "分辨率照片.json", dict(
        reference=FACTOR, results=report, continuous_labels=None, acceptance=False, field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "controls":
        print(controls(*map(Path, sys.argv[2:7]), int(sys.argv[7])))
    else:
        print(evaluate(*map(Path, sys.argv[1:6]), sys.argv[6]))
