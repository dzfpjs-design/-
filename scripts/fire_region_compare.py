"""Score locked regional rules against first views, negative controls and two open camera days."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from scripts import fire_region_model as model, fire_region_extract as extract
from scripts import fire_horizon_follow as previous
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

assess = previous.assess
INDEX = "5734ca6899f4d8c47d89f7be6d8356704e76a7f27b4f972ed9aba85a1f279181"


def fit_and_lock(root, start, horizon, target):
    parts, frames, _ = extract.sources(root, start, horizon, target)
    limit, sets = extract.load(target, INDEX, frames)
    weights = model.fit(parts["train"], sets["train"])
    cuts = model.calibrate(parts["valid"], sets["valid"], weights, limit)
    recipe = dict(weights=weights, cuts=cuts, inputs=INDEX, methods=list(model.METHODS),
                  field_evidence=False, acceptance=False,
                  code=sha256(Path(model.__file__).read_bytes()).hexdigest())
    pin = freeze(target / "评分方案.json", recipe)
    # Finish the decisions before reading assessment annotations or computing metrics.
    results = {k: model.decisions(batch, cuts, weights) for k, batch in sets["replay"].items()}
    key = freeze(target / "区域预测.json", dict(recipe=pin, rows=results))
    return parts, results, pin, key


def first_prompt(group):
    """A later correct localization cannot improve the first picture already seen."""
    hits = [(s["elapsed"], s["hits"]["plus_strict"]) for s in group["rows"]]
    prompted = [(t, v) for t, v in hits if v["response"]]
    correct = [t for t, v in prompted if v["iou50"]]
    return dict(first=prompted[0][0] if prompted else None,
                first_correct=bool(prompted and prompted[0][1]["iou50"]),
                accurate=correct[0] if correct else None)


def first_report(groups):
    cases = [first_prompt(g) for g in groups]
    return dict(total=len(cases), prompted=sum(c["first"] is not None for c in cases),
                first_correct=sum(c["first_correct"] for c in cases),
                by_second=dict(Counter(c["accurate"] for c in cases if c["accurate"] is not None)))


def context(root, fitted):
    used = [r for part in fitted.values() for r in part if not r["supplement"]]
    sites = {r["site"].casefold().strip() for r in used}
    events = {r["event"] for r in used}
    meta = {}
    for part in assess.infer.PARTS[:-1]:
        _, source, _, target = assess.SOURCES[part]
        for row, mark in zip(assess.opened(root, source), assess.opened(root, target), strict=True):
            check(mark["event"] not in events)
            meta[row["digest"]] = (row["site"].casefold().strip(), mark["event"])
    return sites, meta


def extra_metrics(traces, used, meta):
    groups = [g for g in traces if not g["control"]]
    sites = {}
    for g in groups:
        identities = {meta[r["key"]] for r in g["rows"]}
        check(len(identities) == 1)
        site, date = identities.pop()
        if site not in used:
            sites.setdefault(site, []).append(g)
    outside = [g for values in sites.values() for g in values]
    check(len(outside) == 33)
    data = {site: first_report(episodes) for site, episodes in sites.items()}
    return dict(total=first_report(groups), outside=first_report(outside), by_site=data,
                views={g["id"]: first_prompt(g) for g in groups})


def evaluate(root, start, older, horizon, target):
    parts, decisions, plan, key = fit_and_lock(root, start, horizon, target)
    used, metadata = context(root, parts)
    prior = previous.arms(horizon)
    reference = prior["new_limit"]
    original = older / "同日起点复测"
    old, _ = assess.choices(original)
    timeline = previous.cost.observations(root, original, old)
    current = json.loads(read(original / "原模型/baseline.json", assess.BASELINE))["rows"]
    check(reference.keys() == decisions.keys())
    methods = {name: {k: row["strict"] for k, row in prior[name].items()}
               for name in ("old_background", "new_limit")}
    methods.update({name: {k: r[name] for k, r in decisions.items()} for name in model.METHODS})
    methods["current"] = dict.fromkeys(decisions)
    # The first two comparisons must be additive. A change in a frozen decision is an error.
    for k, original_box in methods["new_limit"].items():
        if original_box:
            check(methods["ordered"][k] == original_box)
        if methods["ordered"][k]:
            check(methods["local"][k] is not None)
    report = {}
    for name, boxes in methods.items():
        combined = {k: dict(reference[k], strict=v) for k, v in boxes.items()}
        stats, traces = assess.windows(root, start, combined)
        abroad = assess.external(root, combined, current)
        days, new_periods = previous.compare.timeline(timeline, combined)
        attention = extra_metrics(traces, used, metadata)
        baseline = "plus_strict"
        minute = {s: group["arms"][baseline] for s, group in stats.items()}
        check(abroad.pop("unknown") == 12)
        foreign = {s: group["arms"][baseline] for s, group in abroad.items()}
        report[name] = dict(minute=minute, controls=foreign, added_periods=new_periods,
                            day=days["strict"], attention=attention,
                            changed=sum(boxes[k] != methods["new_limit"][k] for k in boxes))
        print(name, minute["all"]["iou50"], minute["new_site"]["iou50"],
              attention["total"]["first_correct"], foreign["marked"]["iou50"],
              foreign["negative"]["response"], days["strict"]["new_periods"], flush=True)
    for name, (n, m, f) in dict(current=(3, 159, 120), old_background=(10, 187, 129),
                                 new_limit=(7, 162, 122)).items():
        record = report[name]
        check(record["minute"]["all"]["iou50"] == n and record["controls"]["marked"]["iou50"] == m
              and record["controls"]["negative"]["response"] == f)
    return freeze(target / "区域比较.json", dict(
        plan=plan, prediction=key, methods=report, includes_existing=True,
        acceptance=False, field_evidence=False, independent_incidents=None,
        measurement=sha256(Path(__file__).read_bytes()).hexdigest()))


if __name__ == "__main__":
    print(evaluate(*map(Path, sys.argv[1:])))
