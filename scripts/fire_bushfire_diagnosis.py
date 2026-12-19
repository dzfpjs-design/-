"""Diagnose frozen misses after reproducing decisions. Never change the review queue."""

import argparse
from collections import Counter
import os
from pathlib import Path

from scripts import fire_bushfire_replay as replay
from scripts import fire_neighborhood_eval as prior
from scripts.fire_occurrence_source import digest, publish, verified_json

ASSESSMENT = "849565462d0c47f0214dcbbedce79af5d5836361778774975e476ff686ad012e"


def reason(point, *, primary, selected, recurrent, scores, ranks):
    if point in primary or point in selected:
        return "paired_elsewhere"
    if point in recurrent:
        return "recurrent"
    if point not in scores:
        return "no_score"
    if scores[point]["blend"] <= 0:
        return "nonpositive"
    if point in ranks:
        if ranks[point] <= len(selected):
            raise ValueError("Unexpected queue omission")
        return "below_budget"
    x, y = point
    if any((x + i, y + j) in primary for i in (-1, 0, 1) for j in (-1, 0, 1)):
        return "near_primary"
    return "near_candidate"


def reproduce(scene, spec, paths, training):
    templates, history = training
    kernel = prior.signal.template(
        [v for k, v in templates.items() if k != scene["day"]]
    )
    base, scans = replay.raw.read(paths, spec)
    active, old, _ = prior.data.baseline(base, scans, prior.data.AREA)
    stack = prior.data.compose(scans)
    scores = prior.signal.candidates(stack, prior.data.AREA, kernel)
    recurrent = prior.recurrent(history, scene["day"])
    guarded = {p: s for p, s in scores.items() if p not in recurrent}
    queue, fallback = prior.equal_budget(guarded, active, old, "blend")
    if (
        sorted(active) != list(map(tuple, scene["primary"]))
        or list(map(tuple, scene["review"])) != queue
        or fallback
    ):
        raise ValueError("Archive needs separate fallback analysis")
    order = prior.signal.pick(guarded, active, len(guarded), "blend")
    if order[: len(queue)] != queue:
        raise ValueError("Ranking prefix changed")
    ranks = {xy: i + 1 for i, xy in enumerate(order)}
    return (
        base,
        scans,
        dict(
            primary=active,
            selected=set(queue),
            recurrent=recurrent,
            scores=scores,
            ranks=ranks,
        ),
    )


def compare(scene, queue):
    """Keep every scene, including those with no known losses. Re-pair at each depth."""
    parts = scene["parts"]
    cells = [{(c["x"], c["y"]) for c in p["cells"]} for p in parts]
    polar = set().union(*cells)
    refs = replay.groups(polar)
    if [{(x, y) for _, x, y in ref} for ref in refs] != cells:
        raise ValueError("Reference order changed")
    n = len(queue["selected"])
    if not 0 < n < len(queue["ranks"]):
        raise ValueError("Cannot compare adjacent budgets")
    expected = {i for i, p in enumerate(parts) if p["combined"]}
    results = []
    for delta in (-1, 0, 1):
        review = {xy for xy, k in queue["ranks"].items() if k <= n + delta}
        matched = set(replay.support(refs, queue["primary"] | review))
        if delta == 0 and (matched != expected or review != queue["selected"]):
            raise ValueError("Reference pairing changed")
        ids = sorted(
            {parts[i]["uid"] for i in matched if parts[i]["status"] == "within_dates"}
        )
        results.append(
            dict(
                day=scene["day"],
                delta=delta,
                positions=len(review),
                exact=len(review & polar),
                matched=len(matched),
                ids=ids,
                lost=sorted(expected - matched),
                added=sorted(matched - expected),
            )
        )
    return results


def no_score_stage(stack, xy):
    x, y = xy
    box = (x, x, y, y)
    if not len(prior.signal._preselect(stack, box)):
        return "preselection"
    if not any(len(coords) for coords, _ in prior.signal.patches(stack, box)):
        return "incomplete_patch"
    return "compact_response"


def run(archive, root):
    report = verified_json(root / "assessment.json", ASSESSMENT)
    missed = {
        e["uid"]
        for e in report["events"]
        if e["end"] and not any(d["combined"] for d in e["history"])
    }
    paths = tuple(
        archive / sub for sub in ("邻域评估", "交叉核验", "云量与对照", "弱热源实测")
    )
    training = prior.learn(paths)
    rows = []
    comparisons = []
    specs = {s[0]: s for s in prior.data.HOLDOUT}
    for scene in report["scenes"]:
        parts = [p for p in scene["parts"] if p["uid"] in missed]
        day = scene["day"]
        base, scans, queue = reproduce(scene, specs[day], paths, training)
        comparisons.extend(compare(scene, queue))
        stack = prior.data.compose(scans)
        for item in parts:
            for cell in item["cells"]:
                xy = cell["x"], cell["y"]
                sequence = [
                    prior.data.prior._frame(base, scan, *xy) for scan in scans.values()
                ]
                if (
                    int(scans[scene["scans"][-1]][0][xy[1]][0].timestamp())
                    != cell["scan"]
                ):
                    raise ValueError("Observation time changed")
                if sequence[-1]["anomaly"] is True or cell["main"] or cell["review"]:
                    raise ValueError("Do not treat pairing losses as detector misses")
                code = reason(xy, **queue)
                rows.append(
                    dict(
                        uid=item["uid"],
                        day=day,
                        point=xy,
                        anchor=item["anchor"],
                        reason=code,
                        stage=no_score_stage(stack, xy) if code == "no_score" else None,
                        budget=len(queue["selected"]),
                        rank=queue["ranks"].get(xy),
                        power=[p["mw"] for p in cell["raw"]],
                        frames=sequence,
                    )
                )
        print(day, len(parts), flush=True)
    if {r["uid"] for r in rows} != missed or len(missed) != 8 or len(rows) != 16:
        raise ValueError("Unexpected reference population")
    path = root / "diagnosis.json"
    publish(path, dict(assessment=ASSESSMENT, rows=rows, comparisons=comparisons))
    print(Counter(r["reason"] for r in rows))
    print(digest(path.read_bytes()))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for key in ("archive", "root"):
        parser.add_argument(key, type=Path)
    run(**vars(parser.parse_args()))
