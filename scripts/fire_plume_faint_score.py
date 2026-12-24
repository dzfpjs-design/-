"""Score frozen development runs. One decision per first timestamp, across all views."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import torch

from scripts import fire_plume_faint_replay as trial, fire_plume_teacher_assess as old
from scripts.fire_plume_teacher_view import EVALUATION
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, _located, evaluate

DUAL = "61495f58afaadc7e47b81cfdc2797f19805e03b3a36045ffba67b7436539a09f"
METHODS = ("continued", *trial.model.ARMS)
REFERENCE = ("original", "all-both")
EQUAL = tuple("equal_" + m for m in METHODS)


def first(rows, method, clock):
    """A correct later view cannot repair the first view. Unknown isn't a false alarm."""
    require(rows and clock in ("lag", "t"))
    eligible = [r for r in rows if 0 <= r[clock] <= 60 and r["boxes"]]
    if not eligible:
        return dict(status="no_reference", at=None, frames=[])
    seen = [r for r in rows if r[clock] <= 60 and r["prompts"][method]["on"]]
    if not seen:
        return dict(status="missed", at=None, frames=[])
    at = min(r[clock] for r in seen)
    earliest = [r for r in seen if r[clock] == at]
    states = set()
    for r in earliest:
        box = r["prompts"][method]["box"]
        if at < 0:
            states.add("prior")
        elif not r["boxes"] or not box:
            states.add("unknown")
        elif _located(box, r["boxes"]):
            states.add("at_60" if at == 60 else "under_60")
        else:
            states.add("wrong")
    return dict(status=states.pop() if len(states) == 1 else "mixed", at=at,
                frames=sorted(r["id"] for r in earliest))


def summaries(frames, methods, by_view):
    field, clock = ("group", "t") if by_view else ("event", "lag")
    groups = defaultdict(list)
    for r in frames:
        groups[r[field]].append(r)
    result = {}
    for method in methods:
        ledger = {key: first(group, method, clock) for key, group in groups.items()}
        counts = Counter(item["status"] for item in ledger.values())
        prior = [r for r in frames if r[clock] < 0 and r["prompts"][method]["on"]]
        result[method] = dict(
            counts=dict(counts), ledger=ledger, before=len(prior),
            prior_groups=len({r[field] for r in prior}),
            n=len(groups) - counts["no_reference"],
        )
    return result


def reference(row, label, item, zero, index):
    key = (label["group"], label["stamp"])
    require((item["group"], item["at"]) == key == (row["group"], row["stamp"]))
    require(item["key"] == label["digest"] and item["source"] == "window")
    require(row["event"] == label["event"] and row["lag"] == label["stamp"] - zero)
    expected = [label["box"]] if label["box_status"] == "annotated" and label["box"] else []
    require(row["boxes"] == expected and (not expected or label["t"] >= 0))
    prompts = {}
    for name in REFERENCE:
        value = item["results"][name]
        prompts[name] = dict(on=bool(value), box=value["region"] if value else None)
    for name in ("current", *METHODS, *EQUAL):
        box = row["current"] if name == "current" else row[name]["total"]
        prompts[name] = dict(on=bool(row["alarm"] or row["follow"] or box), box=box)
    return dict(id=index, event=row["event"], group=row["group"], t=label["t"],
                lag=row["lag"], stamp=row["stamp"], digest=label["digest"],
                boxes=expected, prompts=prompts)


def ledger(root, dual, rows):
    window = [r for r in read(dual, "selected", DUAL)["decisions"] if r["source"] == "window"]
    labels = trial.model.teacher.source(root)["timeline"]
    zeros = trial.model.teacher.earliest(labels)
    frames = []
    starts = {}
    for i, (r, label, item) in enumerate(zip(rows, labels, window, strict=True)):
        f = reference(r, label, item, zeros[label["event"]], i)
        start = (f["event"], f["stamp"] - f["t"])
        require(starts.setdefault(f["group"], start) == start)
        frames.append(f)
    require(len({(r["group"], r["stamp"]) for r in frames}) == len(frames) == 1105)
    names = tuple(frames[0]["prompts"])
    result = dict(frames=frames)
    for name, by_view, total, marked in (("event", False, 14, 25), ("view", True, 20, 34)):
        clock = "t" if by_view else "lag"
        require(sum(bool(r["boxes"]) and 0 <= r[clock] <= 60 for r in frames) == marked)
        result[name] = summaries(frames, names, by_view)
        require(all(info["n"] == total for info in result[name].values()))
    return result


def verify_plan(output, models, source, ref):
    current = read(output, "models", models)
    plan = read(output, "schedule", current["schedule"])
    baseline = read(source, "schedule", read(source, "models", ref["models"])["schedule"])
    require(plan["samples"] == baseline["samples"])
    pairs = []
    for arm in trial.model.ARMS:
        history = read(output / arm, "selected", current["arms"][arm])["history"]
        pairs.append([s["pairs"] for s in history])
    require(len(pairs) == 2 and pairs[0] == pairs[1] and min(pairs[0]) > 0)
    return dict(uses=sum(pairs[0]), groups=len(plan["sets"]),
                images=len({i for group in plan["sets"] for i in group}))


def compare(inputs, early, source, dual, output, models, index):
    ref = read(source, "evaluation", EVALUATION)
    replayed = trial.verify(output, models, index)
    replayed["continued"] = old.trial.verify(source, ref["models"], ref["replay"])["continued"]
    training = verify_plan(output, models, source, ref)
    limits = {"continued": ref["cutoffs"]["continued"]}
    for name in trial.model.ARMS:
        _, controls = trial.model.restore(output, models, name)
        limits[name] = controls["quality"]["temporal"]["limit"]
    records, contrasts = old.streams(inputs, early)
    groups = {**records, **contrasts}
    require(set(groups) == set(trial.replay.GROUPS))
    pending = {m: [] for m in METHODS}
    for key, rows in groups.items():
        samples = []
        for m in METHODS:
            folder = (source if m == "continued" else output) / m
            samples.append(trial.replay.predictions((*inputs[:-1], folder), key, replayed[m]))
        for row, *entries in zip(rows, *samples, strict=True):
            src, first_item = entries[0]
            require((src["group"], src["stamp"]) == (row["group"], row["stamp"]))
            for m, (other, entry) in zip(METHODS, entries, strict=True):
                require(src == other and entry["state"] == first_item["state"])
                old.attach(row, m, entry, limits[m])
                if key in contrasts and (point := old.pick(row, entry)):
                    pending[m].append(point["score"])
                row["saved_" + m] = entry
    budget = ref["budget"]
    equal = {m: old.budget(pending[m], budget) for m in METHODS}
    for rows in groups.values():
        for row in rows:
            for m in METHODS:
                old.attach(row, "equal_" + m, row.pop("saved_" + m), equal[m])
    metrics = evaluate(records, list(METHODS))
    matched = evaluate(records, list(EQUAL))
    for report, name, stored in ((metrics, "continued", "metrics"),
                                  (matched, "equal_continued", "matched")):
        for section in ("timeline", "before", "early", "edge", "inclusive", "days", "additional"):
            require(report[section]["methods"][name] == ref[stored][section]["methods"][name])
    work = {k: _burden(rows, (*METHODS, *EQUAL)) for k, rows in contrasts.items()}
    for m in EQUAL:
        require(sum(s["methods"][m]["added"] for s in work.values()) == budget)
    timeline = ledger(inputs[0], dual, records["timeline"])
    return seal(output / "evaluation.json", dict(
        models=models, replay=index, reference=EVALUATION, previous=DUAL,
        code=code("fire_plume_faint_score", "fire_refine_metrics", "fire_plume_teacher_assess"),
        training=training, groups={k: len(rows) for k, rows in groups.items()},
        acceptance=False, field_evidence=False, metrics=metrics, matched=matched,
        budget=budget, cutoffs=limits, diagnostic=equal, controls=work, first=timeline,
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.replay.data.paths(parser)
    for field in ("early", "source", "dual", "result"):
        parser.add_argument(field, type=Path)
    parser.add_argument("models")
    parser.add_argument("index")
    *inputs, early, source, dual, dest, models, index = vars(parser.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    print("evaluation", compare(inputs, early, source, dual, dest, models, index), flush=True)
