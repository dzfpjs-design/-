"""Evaluate locked, stage-matched first prompts and trace early misses at full grid depth."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import torch
from generic_agents.fire_watch_focus import compact
from scripts import fire_plume_transmission as trial, fire_plume_faint_score as prior
from scripts import fire_plume_teacher_trace as trace, fire_plume_original_assess as old
from scripts.fire_plume_faint_review import FROZEN
from scripts.fire_plume_faint_sky import EVALUATION
from scripts.fire_refine_data import read, seal, require, code
from scripts.fire_refine_metrics import evaluate, _located
from scripts.fire_site_report import eligible

ARMS = trial.ARMS
METHODS = (*ARMS, *("fixed_" + a for a in ARMS if a != "watch"))


def bound(args, path, index):
    meta = read(path, "index", index)
    require(set(meta["groups"]) == set(trial.GROUPS))
    require(read(path, "protocol", meta["policy"]) == trial.protocol())
    result = {}
    for name in trial.GROUPS:
        source = trial.Inputs(args, name)
        item = read(path / name, "index", meta["groups"][name])
        pin = item["inputs"]
        require(read(path / name, "inputs", pin) ==
                dict(policy=meta["policy"], name=name, identities=source.identity))
        rows = []
        for i, digest in zip(range(0, len(source.rows), trial.STEP), item["parts"], strict=True):
            part = read(path / name, str(i), digest)
            rows.extend(trial.validate(part, pin, source.identity, i))
        result[name] = source, rows
    return result


def thresholds(labels, predictions):
    result = {}
    for arm in ARMS:
        candidates = [dict(state="ok", **point) if (point := r["points"][arm])
                      else dict(state="unavailable") for r in predictions]
        result[arm] = trial.raw.calibrate(labels, candidates)
        require(arm == "independent" or result[arm]["negative"] == 151)
    return result


def classify(detail, point, row, limit):
    if not detail:
        return "unavailable"
    if not old.previous.permitted(row):
        return "existing" if row["alarm"] or row["follow"] or row["current"] else "quality"
    if not detail["grid"]:
        return "no_box"
    rank = detail["peak"]
    if not rank:
        return "not_peak"
    if rank > 1:
        return "outscored"
    require(_located(compact(point["box"]), row["boxes"]))
    return "shown" if eligible(point["score"], limit) else "below"


def diagnose(source, preds, rows, net, limits, missed):
    """Replay the exact batches that contain independently annotated early locations."""
    wanted = {i for i, r in enumerate(rows) if r["boxes"] and 0 <= r["lag"] <= 60}
    result = []
    with ThreadPoolExecutor(6) as pool:
        cache = {}
        for begin in sorted({i // trial.BATCH * trial.BATCH for i in wanted}):
            ids = range(begin, min(begin + trial.BATCH, len(rows)))
            batch = source.batch(ids, pool, cache)
            records = {}
            for i in ids:
                if i not in wanted:
                    continue
                r = rows[i]
                records[i] = dict(id=i, event=r["event"], lag=r["lag"], group=r["group"],
                                  missed=r["event"] in missed, boxes=r["boxes"], arms={})
                require(cache[i]["high"] == preds[i]["high"])
            for arm in ARMS:
                for i, frame in zip(ids, trial.predict(net, batch, arm), strict=True):
                    if i not in wanted:
                        continue
                    point = preds[i]["points"][arm]
                    require((point is None) == (frame is None))
                    stats = None
                    if frame is not None:
                        chosen = trial.fit.full.networks.decode(frame, 20)["quality"]
                        require(point == chosen[0])
                        stats = trace.trace(frame, rows[i]["boxes"][0], chosen)
                    state = classify(stats, point, rows[i], limits[arm]["limit"])
                    require((state == "shown") == _located(rows[i][arm]["extra"], rows[i]["boxes"]))
                    records[i]["arms"][arm] = dict(reason=state, stats=stats, point=point)
            result.extend(records.values())
    require(len(result) == 25 and sum(c["missed"] for c in result) == 14)
    return result


def run(args, quality, early, previous, output, index):
    root = args[0]
    bundle = bound(args, output, index)
    ref = read(previous, "evaluation", EVALUATION)
    observed = read(previous, "persistent", FROZEN)
    missed = {k for k, v in observed["event"]["persistent"]["ledger"].items()
              if v["status"] == "missed"}
    require(len(missed) == 8 and ref["models"] == trial.MODEL)
    net, calibration = trial.fit.restore(previous, trial.MODEL, "attenuated")
    net.to("mps")
    limits = thresholds(trial.raw.source(root)["valid"], bundle["valid"][1])
    require(limits["watch"]["limit"] == calibration["quality"]["temporal"]["limit"]
            == ref["cutoffs"]["attenuated"])
    locked = prior.trial.verify(previous, ref["models"], ref["replay"])["attenuated"]
    records, _ = prior.old.streams((*args, quality), early)
    frames, paired = [], {}
    for name in ("timeline", "days"):
        source, predictions = bundle[name]
        checks = prior.trial.replay.predictions((*args, previous / "attenuated"), name, locked)
        counts = Counter()
        for i, (row, pred, identity, (origin, frozen)) in enumerate(
            zip(records[name], predictions, source.identity, checks, strict=True)
        ):
            require((row["group"], row["stamp"]) == (identity["group"], identity["stamp"]))
            require(origin["digest"] == identity["digest"] and identity["reason"] == frozen["state"])
            watch = frozen["predictions"]["quality"][0] if frozen["state"] == "ok" else None
            require(watch == pred["points"]["watch"])
            independent = pred["points"]["independent"]
            counts[("both" if watch else "source_only") if independent
                   else ("watch_only" if watch else "neither")] += 1
            for method in METHODS:
                arm = method.removeprefix("fixed_")
                threshold = "watch" if arm != method else arm
                row[method] = old.decision(row, pred["points"][arm], limits[threshold]["limit"])
            if name == "timeline":
                frame = observed["frames"][i]
                require(frame["digest"] == origin["digest"] and frame["boxes"] == row["boxes"])
                prompts = {m: dict(on=bool(row["alarm"] or row["follow"] or row[m]["total"]),
                                   box=row[m]["total"]) for m in METHODS}
                require(prompts["watch"] == frame["prompts"]["faint"])
                frames.append(dict(frame, prompts=prompts))
        paired[name] = dict(counts)
    metrics = evaluate(dict(records, additional=[]), list(METHODS))
    del metrics["additional"]
    for section, item in metrics.items():
        if isinstance(item, dict) and "methods" in item:
            require(item["methods"]["watch"] == ref["metrics"][section]["methods"]["attenuated"])
    events = prior.summaries(frames, METHODS, False)
    require(events["watch"] == observed["event"]["faint"])
    cases = diagnose(*bundle["timeline"], records["timeline"], net, limits, missed)
    return seal(output / "assessment.json", dict(
        index=index, reference=EVALUATION, selection=FROZEN, acceptance=False, field_evidence=False,
        code=code("fire_plume_transmission_score", "fire_plume_teacher_trace", "fire_plume_faint_score",
                  "fire_refine_metrics", "fire_plume_original_assess"),
        paired=paired, limits=limits, events=events, views=prior.summaries(frames, METHODS, True),
        metrics=metrics, cases=cases,
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.raw.data.paths(parser)
    for field in ("early", "previous_run", "output_dir"):
        parser.add_argument(field, type=Path)
    parser.add_argument("index")
    *inputs, quality, early, previous, output, index = vars(parser.parse_args()).values()
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    print("assessment", run(inputs, quality, early, previous, output, index))
