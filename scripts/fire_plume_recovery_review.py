"""Score recovered inputs with the frozen model's original threshold, by camera behavior."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import fire_plume_recover as run
from scripts import fire_plume_quality_assess as audit
from scripts.fire_refine_data import read, code, require, seal
from scripts.fire_refine_metrics import evaluate, _burden
from scripts.fire_site_report import eligible

BASELINE = "42fb899879743455ade8cf7fdde927744f0c421a0c82d53f659cb1680bcab761"
# Visual grouping of already-open clips. Used only for reporting after prediction.
MOVING = {"pos01", "pos04", "pos09", "pos10", "pos11", "pos12", "pos13"}


def added(v, cut):
    if (
        v
        and v["state"] == "recovered"
        and v["visible"]
        and eligible(v["point"]["score"], cut)
    ):
        return audit.compact(v["point"]["box"])


def summary(items, cut):
    rows = [i for i in items if i]
    return Counter(
        failed=len(rows),
        recovered=sum(r["state"] == "recovered" for r in rows),
        stable=sum(
            r["state"] == "recovered" and set(r["modes"]) == {"stable"} for r in rows
        ),
        hints=sum(bool(added(v, cut)) for v in rows),
    )


def recordings(args, fetch, cut):
    out = args[-2] / "ordered"
    previous = read(out, "report", run.ORDERED)
    prior = read(out, "predictions", previous["predictions"])
    recordings = {}
    totals = {name: Counter() for name in ("moving", "steady", "negative")}
    for meta in read(
        args[0] / "连续视频/FIRESENSE", "manifest", run.short.ext.video.MANIFEST
    ):
        key = meta["sha256"]
        old = run.short.restore(out / key, prior["policy"], prior["pins"][key])
        ledger, values = fetch(key)
        for row, ref in zip(old, ledger, strict=True):
            require(
                (row["jpeg"], row["state"], row["media"])
                == (ref["key"], ref["state"], ref["time"])
            )
        original = run.short.summary(old, cut)
        require(original == previous["firesense"][meta["file"]])
        label = Path(meta["file"]).name[4:9]
        group = (
            "moving"
            if label in MOVING
            else ("negative" if label.startswith("neg") else "steady")
        )
        report = summary(values, cut)
        require(report["failed"] == original["states"]["alignment"])
        report.update(
            frames=len(old),
            available=original["states"]["ok"],
            previous=original["hints"],
            previous_clips=int(bool(original["hints"])),
            clips=1,
            after_clips=int(bool(original["hints"] + report["hints"])),
        )
        recordings[label] = dict(group=group, **report)
        totals[group].update(report)
    require(len(recordings) == 22 and sum(v["frames"] for v in totals.values()) == 2865)
    return dict(clips=recordings, totals=totals)


def attach(args, name, records, fetch, original, cuts):
    ledger, values = fetch(name)
    cut = cuts["quality"]["temporal"]["limit"]
    old = run.legacy.predictions(args[:7], name, original)
    for r, src, v, (frame, p) in zip(records, ledger, values, old, strict=True):
        require(
            r["group"] == src["source"] == frame["group"]
            and r["stamp"] == src["time"] == frame["stamp"]
        )
        require(src["key"] == frame["watch"] and src["state"] == p["state"])
        default = audit.choices(r, p, cuts)["quality"]
        r["quality"] = default
        if not v or v["state"] != "recovered":
            r["new"] = default
        else:
            require(not default["ready"] and not default["extra"])
            extra = added(v, cut) if audit.permitted(r) else None
            r["new"] = dict(ready=True, extra=extra, total=r["current"] or extra)
    return summary(values, cut)


def controls(args, fetch, arms, baseline, original, cuts):
    rep = audit.replay
    root, _, _, _, archive, previous, *_ = args
    prior = read(archive / "controls", "report", rep.CONTROL)
    streams, counts = rep.controls.measure(
        rep.controls.source(root), archive, "mps", prior["base"], prior["forecasts"][0]
    )
    require(counts == prior["mps"] and set(streams) == set(audit.COUNTS))
    info = read(previous / "peaks", "index", rep.PEAKS)
    stats = {}
    for name, rows in streams.items():
        outputs = []
        for i, pin in enumerate(info["parts"][name]):
            outputs.extend(
                v["scores"] for v in read(previous / "peaks" / name, str(96 * i), pin)
            )
        rep.process(rows, outputs, arms)
        require(_burden(rows, rep.METHODS) == baseline["controls_by_group"][name])
        stats[name] = attach(args, name, rows, fetch, original, cuts)
    all_rows = [r for part in streams.values() for r in part]
    require(len(all_rows) == 7918)
    return dict(
        groups=stats,
        work={
            name: _burden(v, ["quality", "new"])
            for name, v in dict(streams, all=all_rows).items()
        },
    )


def evaluate_run(args, early, pin):
    root, encoded, site, micro, archive, previous, model, _, out = args
    folder = out / "replay"
    saved = read(folder, "index", pin)
    old = read(model / "replay", "index", run.PREDICTIONS)
    require(
        read(model / "replay", "protocol", old["policy"])
        == run.legacy.policy(run.MODEL)
    )
    _, cuts = run.legacy.train.restore(model, run.MODEL)
    cut = cuts["quality"]["temporal"]["limit"]
    require(read(folder, "policy", saved["policy"]) == run.policy(cut))
    seen = set()

    def fetch(name):
        require(name not in seen)
        seen.add(name)
        return run.restore(folder / name, name, saved["policy"], saved["groups"][name])

    movies = recordings(args, fetch, cut)
    rep = audit.replay
    baseline = read(previous, "evaluation", audit.EVALUATION)
    arms = read(previous, "rank", rep.MODEL)["arms"]
    initial, _, records, _ = rep._run(
        root, encoded, site, early, micro, archive, arms, "mps"
    )
    require(initial == baseline["initial"])
    groups = {
        key: attach(args, key, rows, fetch, old, cuts) for key, rows in records.items()
    }
    metrics = evaluate(records, ["quality", "new"])
    cases = controls(args, fetch, arms, baseline, old, cuts)
    reference = read(model, "evaluation", BASELINE)
    for name in (
        "timeline",
        "early",
        "inclusive",
        "edge",
        "additional",
        "days",
        "before",
    ):
        require(
            metrics[name]["methods"]["quality"]
            == reference["metrics"][name]["methods"]["quality"]
        )
    for name, result in cases["work"].items():
        require(
            result["methods"]["quality"]
            == reference["controls"][name]["work"]["methods"]["quality"]
        )
    require(seen == set(saved["groups"]))
    return seal(
        out / "evaluation.json",
        dict(
            predictions=pin,
            prior=BASELINE,
            acceptance=False,
            field_evidence=False,
            metrics=metrics,
            work=cases,
            groups=groups,
            movies=movies,
            code=code("fire_plume_recovery_review", "fire_refine_metrics"),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    run.legacy.data.paths(parser)
    parser.add_argument("previous_round", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("early", type=Path)
    parser.add_argument("pin")
    *paths, early, pin = vars(parser.parse_args()).values()
    print(evaluate_run(tuple(paths), early, pin))
