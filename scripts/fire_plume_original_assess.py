"""Audit sealed original/watch comparisons against the unchanged operational cue path."""

import argparse
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from scripts import fire_plume_original as trial
from scripts import fire_plume_quality_assess as previous
from scripts.fire_refine_data import read, seal, require, code
from scripts.fire_refine_metrics import evaluate, _located
from scripts.fire_site_report import eligible

REFERENCE = "42fb899879743455ade8cf7fdde927744f0c421a0c82d53f659cb1680bcab761"
ARMS = trial.ARMS


def load(args, name, index):
    folder = args[-1] / "paired" / name
    info = read(folder, "index", index["groups"][name])
    identity = read(folder, "inputs", info["key"])
    rows = trial.inputs(args, name)[0]
    require(
        identity
        == dict(
            name=name,
            protocol=index["protocol"],
            thresholds=None if name == "valid" else index["thresholds"],
            rows=rows,
        )
    )
    values = []
    for start, pin in zip(range(0, len(rows), trial.STEP), info["parts"], strict=True):
        values.extend(trial.block(folder, start, info["key"], rows, pin))
    return rows, values


def locked(args, pin):
    folder = args[-1] / "paired"
    index = read(folder, "index", pin)
    require(set(index["groups"]) == set(trial.GROUPS))
    require(read(folder, "protocol", index["protocol"]) == trial.policy())
    lock = read(folder, "cutoffs", index["thresholds"])
    _, valid = load(args, "valid", index)
    cuts = trial.thresholds(args[0], valid)
    require(
        lock
        == dict(protocol=index["protocol"], valid=index["groups"]["valid"], cuts=cuts)
    )
    return index, {arm: cuts[arm]["limit"] for arm in ARMS}


def decision(row, point, limit):
    free = previous.permitted(row)
    candidate = compact(point["box"]) if point is not None else None
    show = bool(candidate and free and eligible(point["score"], limit))
    extra = candidate if show else None
    return dict(extra=extra, total=row["current"] or extra, ready=point is not None)


def attach(rows, identity, values, cuts):
    for r, src, points in zip(rows, identity, values, strict=True):
        require(src["stamp"] == r["stamp"] and src["group"] == r["group"])
        require(r["photo"]["ready"] == (src["state"] == "ok") == (points is not None))
        for arm in ARMS:
            p = points[arm] if points else None
            r[arm] = decision(r, p, cuts[arm])
            if arm != "watch":
                r[arm + "_same"] = decision(r, p, cuts["watch"])
        r["paired"] = points


def inspect(rows):
    """Distinguish missing locations, score rejection and occupied review slots."""
    annotated = [r for r in rows if r["boxes"]]
    report = {}
    for arm in ARMS:
        shown = set()
        potential = set()
        free = set()
        for i, r in enumerate(annotated):
            if _located(r[arm]["total"], r["boxes"]):
                shown.add(i)
            if r["paired"] and _located(compact(r["paired"][arm]["box"]), r["boxes"]):
                potential.add(i)
                if previous.permitted(r):
                    free.add(i)
        require(
            sum(bool(_located(r[arm]["extra"], r["boxes"])) for r in annotated)
            == len(free & shown)
        )
        report[arm] = dict(
            raw=len(potential),
            free=len(free),
            score_rejected=len(free - shown),
            located=len(shown),
            located_events=sorted({annotated[i]["event"] for i in shown}),
        )
    return report


def compare(previous_metrics, metrics):
    for name in (
        "timeline",
        "early",
        "edge",
        "inclusive",
        "additional",
        "before",
        "days",
    ):
        old = previous_metrics[name]["methods"]
        new = metrics[name]["methods"]
        if "current" in old:
            require(old["current"] == new["current"])
        require(old["quality"] == new["watch"])


def run(args, early, pin):
    root, encoded, site, micro, archive, context, model, out = args
    index, cuts = locked(args, pin)
    reference = read(model, "evaluation", REFERENCE)
    require(reference["model"] == trial.MODEL and reference["acceptance"] is False)
    replay = previous.replay
    prior = read(context, "rank", replay.MODEL)
    initial, _, records, _ = replay._run(
        root, encoded, site, early, micro, archive, prior["arms"], "mps"
    )
    require(initial == read(context, "evaluation", previous.EVALUATION)["initial"])
    require(set(records) == set(trial.GROUPS[1:]))
    for name, rows in records.items():
        identity, values = load(args, name, index)
        attach(rows, identity, values, cuts)
    metrics = evaluate(records, [*ARMS, *(a + "_same" for a in ARMS if a != "watch")])
    compare(reference["metrics"], metrics)
    rows = records["timeline"]
    audit = dict(
        whole=inspect(rows),
        strict=inspect([r for r in rows if 0 <= r["lag"] < 60]),
        inclusive=inspect([r for r in rows if 0 <= r["lag"] <= 60]),
    )
    for part, window in (
        ("whole", "timeline"),
        ("strict", "early"),
        ("inclusive", "inclusive"),
    ):
        for arm, v in audit[part].items():
            m = metrics[window]["methods"][arm]
            require(
                v["located"] == m["located"] and len(v["located_events"]) == m["events"]
            )
    return seal(
        out / "evaluation.json",
        dict(
            acceptance=False,
            field_evidence=False,
            predictions=pin,
            reference=REFERENCE,
            cuts=cuts,
            metrics=metrics,
            audit=audit,
            code=code(
                "fire_plume_original_assess",
                "fire_refine_metrics",
                "fire_site_report",
                "fire_plume_quality_assess",
            ),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.data.paths(parser)
    parser.add_argument("dest", type=Path)
    parser.add_argument("early", type=Path)
    parser.add_argument("pin")
    *args, early, pin = vars(parser.parse_args()).values()
    print(run(tuple(args), early, pin))
