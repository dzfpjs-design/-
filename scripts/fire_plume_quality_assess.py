"""Join frozen development predictions once, separating search coverage from operator workload."""

import argparse
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from generic_agents.smoke_sequence import _aligned
from scripts import fire_plume_quality_replay as frozen
from scripts.fire_plume_context_review import EVALUATION
from scripts.fire_refine_data import code, read, seal, require
from scripts.fire_refine_metrics import evaluate, _burden, _located
from scripts.fire_site_report import eligible
from scripts.fire_veil_data import replay, COUNTS, paths

MODEL = "f2db83935eadf39c3955c70bc1fca61b98369971b9ba7865cf5fb87b9d1c3098"
HEADS = frozen.detector.HEADS
METHODS = (
    "photo",
    "context",
    "history",
    "combined",
    "corroborated",
    "nearby",
    *HEADS,
    *(h + "_all" for h in HEADS),
    *(h + "_fixed" for h in HEADS),
)
STATES = ("ok", "history", "alignment")


def permitted(r):
    # Historical availability is a property of the input path, not of
    # the current picture. Neither path may obscure an operational cue.
    return r["good"] and not (r["alarm"] or r["follow"] or r["current"])


def choices(r, entry, cuts):
    state = entry["state"]
    temporal = state == "ok"
    require(
        state in STATES
        and r.get("state", state) == state
        and r["photo"]["ready"] == temporal
    )
    fixed = r["photo"]["extra"]
    allowed = permitted(r)
    require(not fixed or (temporal and allowed))
    results = {}
    for head in HEADS:
        cut = cuts[head]["temporal" if temporal else "single"]["limit"]
        point = entry["predictions"][head][0]
        box = compact(point["box"])
        extra = box if allowed and eligible(point["score"], cut) else None
        for suffix, ready, value in (
            ("", temporal, extra if temporal else None),
            ("_all", True, extra),
            ("_fixed", temporal, (box or fixed) if fixed else None),
        ):
            results[head + suffix] = dict(
                ready=ready, extra=value, total=r["current"] or value
            )
        require(bool(results[head + "_fixed"]["extra"]) == bool(fixed))
        if temporal:
            require(results[head] == results[head + "_all"])
    # Exploratory combinations on open groups only. Both localizers depend
    # on the same camera. A match cannot count as independent evidence.
    direct = results["quality"]["extra"]
    anchor = compact(entry["predictions"]["quality"][0]["box"])
    close = bool(fixed and anchor and _aligned(fixed, anchor))
    for name, mark in (
        ("combined", direct or fixed),
        ("corroborated", direct if close else None),
        ("nearby", direct or (fixed if close else None)),
    ):
        require(not mark or temporal and allowed)
        results[name] = dict(ready=temporal, extra=mark, total=r["current"] or mark)
    return results


def stratify(rows):
    result = {}
    for state in STATES:
        group = [r for r in rows if r["input_state"] == state]
        marked = [r for r in group if r.get("boxes")]
        result[state] = dict(
            frames=len(group),
            marked=len(marked),
            free=sum(bool(permitted(r)) for r in group),
            marked_free=sum(bool(permitted(r)) for r in marked),
            methods={
                name: dict(
                    ready=sum(bool(r[name]["ready"]) for r in group),
                    extra=sum(bool(r[name]["extra"]) for r in group),
                    located=sum(_located(r[name]["extra"], r["boxes"]) for r in marked),
                )
                for name in METHODS
            },
        )
    require(sum(d["frames"] for d in result.values()) == len(rows))
    return result


def attach(args, name, rows, record, cuts):
    inventory = []
    for r, (source, item) in zip(
        rows, frozen.predictions(args, name, record), strict=True
    ):
        require(r["group"] == source["group"] and r["stamp"] == source["stamp"])
        r.update(choices(r, item, cuts))
        r["input_state"] = item["state"]
        if name == "timeline" and r["boxes"]:
            ranks = {}
            for head, points in item["predictions"].items():
                ranks[head] = next(
                    (
                        j
                        for j, p in enumerate(points, 1)
                        if _located(compact(p["box"]), r["boxes"])
                    ),
                    None,
                )
            inventory.append(
                dict(
                    event=r["event"],
                    group=r["group"],
                    stamp=r["stamp"],
                    lag=r["lag"],
                    state=item["state"],
                    free=bool(permitted(r)),
                    ranks=ranks,
                    located={
                        name: _located(r[name]["total"], r["boxes"]) for name in METHODS
                    },
                )
            )
    return inventory


def compare(rows):
    def events(name):
        return {r["event"] for r in rows if r["located"][name]}

    output = {}
    for name in METHODS:
        present = events(name)
        output[name] = dict(
            events=sorted(present),
            gained=sorted(present - events("photo")),
            lost=sorted(events("photo") - present),
        )
    for head in HEADS:
        require(events(head) <= events(head + "_all"))
        output[head + "_all"]["single_only"] = sorted(
            events(head + "_all") - events(head)
        )
    return output


def controls(args, index, cuts, old, reference):
    root, _, _, _, archive, previous, _ = args
    report = read(archive / "controls", "report", replay.CONTROL)
    streams, counts = replay.controls.measure(
        replay.controls.source(root),
        archive,
        "mps",
        report["base"],
        report["forecasts"][0],
    )
    require(counts == report["mps"] and set(streams) == set(COUNTS))
    parts = read(previous / "peaks", "index", replay.PEAKS)
    for name, rows in streams.items():
        original = []
        for k, pin in enumerate(parts["parts"][name]):
            original.extend(
                r["scores"] for r in read(previous / "peaks" / name, str(96 * k), pin)
            )
        replay.process(rows, original, old)
        require(_burden(rows, replay.METHODS) == reference["controls_by_group"][name])
        attach(args, name, rows, index, cuts)
        print(name, len(rows), flush=True)
    combined = [r for group in streams.values() for r in group]
    require(len(combined) == 7918)
    return {
        key: dict(work=_burden(v, METHODS), states=stratify(v))
        for key, v in dict(streams, all=combined).items()
    }


def run(args, early, pin):
    root, encoded, site, micro, archive, previous, out = args
    index = read(out / "replay", "index", pin)
    require(set(index["parts"]) == set(frozen.GROUPS))
    require(read(out / "replay", "protocol", index["policy"]) == frozen.policy(MODEL))
    _, cuts = frozen.train.restore(out, MODEL)
    original = read(previous, "evaluation", EVALUATION)
    prior = read(previous, "rank", replay.MODEL)
    require(
        original["model"] == replay.MODEL
        and prior["code"] == code("fire_plume_context", "fire_plume_context_fit")
    )
    initial, _, records, _ = replay._run(
        root, encoded, site, early, micro, archive, prior["arms"], "mps"
    )
    require(initial == original["initial"])
    slots = {
        name: attach(args, name, rows, index, cuts) for name, rows in records.items()
    }
    metrics = evaluate(records, METHODS)
    inventory = slots["timeline"]
    include = [r for r in inventory if 0 <= r["lag"] <= 60]
    require(len(inventory) == 226 and len(include) == 25)
    breakdown = {name: stratify(rows) for name, rows in records.items()}
    breakdown["before"] = stratify([r for r in records["timeline"] if r["before"]])
    breakdown["inclusive"] = stratify(
        [r for r in records["timeline"] if 0 <= r["lag"] <= 60]
    )
    comparisons = dict(whole=compare(inventory), inclusive=compare(include))
    groups = controls(args, index, cuts, prior["arms"], original)
    for usage in (
        metrics["days"],
        metrics["before"],
        *[g["work"] for g in groups.values()],
    ):
        for head in HEADS:
            require(usage["methods"][head + "_fixed"] == usage["methods"]["photo"])
    for k in METHODS:
        require(
            len(comparisons["inclusive"][k]["events"])
            == metrics["inclusive"]["methods"][k]["events"]
        )
    print(
        "evaluation",
        seal(
            out / "evaluation.json",
            dict(
                acceptance=False,
                field_evidence=False,
                model=MODEL,
                predictions=pin,
                baseline=EVALUATION,
                exploratory=["combined", "corroborated", "nearby"],
                metrics=metrics,
                controls=groups,
                states=breakdown,
                inventory=inventory,
                changes=comparisons,
                code=code("fire_plume_quality_assess", "fire_refine_metrics"),
            ),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("pin")
    opts = vars(parser.parse_args())
    early = opts.pop("early")
    pin = opts.pop("pin")
    run(tuple(opts.values()), early, pin)
