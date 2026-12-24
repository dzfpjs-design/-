"""Retain a high-plume candidate only on a fresh, spatially matching next minute."""

import argparse
from pathlib import Path

import numpy as np

from scripts import fire_plume_faint_sky as horizon
from scripts.fire_plume_context import _iou
from scripts.fire_refine_data import code, read, require, seal
from scripts.fire_refine_metrics import _burden, _located, evaluate

SKY = "5402aabfbc39926a3bf241cc3eea468db667174be0628a5f778f88e804be8ec0"
METHODS = (*horizon.LOCAL, "persistent")


def supports(prior, now, refs, box):
    if prior is None or not box or not refs:
        return False
    prev, other = prior
    return bool(
        other and prev["group"] == now["group"] and prev["size"] == now["size"]
        and prev["watch"] != now["watch"] and prev["stamp"] == refs[0]
        and 48 <= now["stamp"] - prev["stamp"] <= 72
        and _iou(np.asarray(box), np.asarray(other)) >= 0.30
    )


def attach(rows, source, meta, traces):
    seen = {a["id"]: a for a in traces}
    require(len(seen) == len(traces))
    last, changes = {}, []
    for i, (row, src, (refs, _, ready)) in enumerate(zip(rows, source, meta, strict=True)):
        g = src["group"]
        require((g, src["stamp"]) == (row["group"], row["stamp"]))
        prior = last.get(g)
        require(prior is None or prior[0]["stamp"] < src["stamp"])
        trace = seen.pop(i, None)
        box, offset = None, None
        if trace:
            require(ready and src["watch"] == trace["watch"]
                    and horizon.scoring.old.baseline.permitted(row))
            box, offset = trace["box"], trace["offset"]
        extra = horizon.choices(row, None, box, offset)
        restore = bool(box and not extra["faint_center"] and supports(prior, src, refs, box))
        extra["persistent"] = box if restore else extra["faint_center"]
        if restore:
            changes.append(dict(id=i, prior=prior[0]["stamp"], waited=src["stamp"] - prior[0]["stamp"]))
        last[g] = src, box
        for m in METHODS:
            row[m] = dict(ready=ready, extra=extra[m], total=row["current"] or extra[m])
    require(not seen)
    return changes


def first_correct(rows, name):
    result = {}
    for row in sorted(rows, key=lambda r: r["stamp"]):
        if _located(row[name]["total"], row["boxes"]):
            result.setdefault(row["event"], row["lag"])
    return result


def compare(inputs, early, output):
    previous = read(output, "sky-summary", SKY)
    records, controls = horizon.scoring.old.streams(inputs, early)
    changes = {}
    for name in previous["traces"]:
        _, _, src, meta, _ = horizon.scoring.trial.replay.data.split(*inputs[:-1], name)
        rows = records[name] if name in records else controls[name]
        changes[name] = attach(rows, src, meta, previous["traces"][name])
    metrics = evaluate(dict(records, additional=[]), list(METHODS))
    del metrics["additional"]
    work = {k: _burden(rows, METHODS) for k, rows in controls.items()}
    for name, report in metrics.items():
        if isinstance(report, dict) and "methods" in report:
            for m in horizon.LOCAL:
                require(report["methods"][m] == previous["metrics"][name]["methods"][m])
    for name, group in work.items():
        for m in horizon.LOCAL:
            require(group["methods"][m] == previous["controls"][name]["methods"][m])
    frames = []
    for r, f in zip(records["timeline"], previous["frames"], strict=True):
        require((r["group"], r["stamp"], r["boxes"]) == (f["group"], f["stamp"], f["boxes"]))
        prompts = {}
        for m in METHODS:
            value = r[m]["total"]
            prompts[m] = dict(box=value, on=bool(value or r["alarm"] or r["follow"]))
        require(all(prompts[m] == f["prompts"][m] for m in horizon.LOCAL))
        frames.append(dict(f, prompts=prompts))
    return seal(output / "persistent.json", dict(
        code=code("fire_plume_faint_persist", "fire_plume_context", "fire_plume_faint_sky",
                  "fire_plume_faint_score", "fire_refine_metrics"),
        acceptance=False, field_evidence=False, sky=SKY, metrics=metrics,
        controls=work, changes=changes, frames=frames,
        first_correct={m: first_correct(records["timeline"], m) for m in METHODS},
        event=horizon.scoring.summaries(frames, METHODS, False),
        view=horizon.scoring.summaries(frames, METHODS, True),
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    horizon.scoring.trial.replay.data.paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("output_dir", type=Path)
    *inputs, early, output = vars(parser.parse_args()).values()
    print("score", compare(inputs, early, output), flush=True)
