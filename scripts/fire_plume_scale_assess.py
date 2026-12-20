"""Evaluate unchanged operational cues, calibrated supplements and fixed-volume relocations."""

import argparse
from pathlib import Path

import numpy as np

from scripts import fire_plume_scale_fit as train
from scripts.fire_plume_context_review import EVALUATION
from scripts.fire_refine_data import code, read, seal, require
from scripts.fire_refine_metrics import _located, evaluate, _burden
from scripts.fire_veil_data import replay, COUNTS, paths, proposals, WEIGHTS
from generic_agents.fire_watch_focus import compact

MODEL = "1db5e1ebd9905403f8e942912b19c8aed0e59f3501bc0fb04d5af8ab215cb372"
BASELINE = "f3386a30136f6f546880109d3187513433cc12653e8e8045030d073a36199084"
PINS = {
    "timeline": "b4098ee797fce3f286024ddceed5fcd6c56961a8bf1b8dddc5b89322c7ed2813",
    "additional": "8376084f79c50ed81e7db7c04c4b2ec9fa44d857b33cc07a766aacc14c44a7e3",
    "days": "e1463a9775dafc13830982116174649f3a87fedcff44d7071d1e97a480b17e20",
    "near": "8a141d097adc57d95b20c8f468eed9693e804a1f6177a9f965ddcbbb04d68f0b",
    "coast": "924567f130a291fe004c0966ee471a3d78df98b3f9a6c67a10e410a2686f0bc0",
    "reserved": "7bc1c97cb9e7bde0065e69d98634f237498b8c17ad31536343f4e6e4da53a80a",
    "ihvy-n": "1ad95223c9cc14d06f26863a746873ae1afeabd75ba8e0f5376657e6ef966f1b",
    "chino-n": "b74af3017765d499cbbc5dfc2f520fe58a9cd7cb703da21527dfff14c6a19fa3",
    "signal-n": "6b3feb03440fe02a6a4a522060e5794aa28162bfb937be61b2eab69ad8004e01",
    "sedgwick-n": "812060b6a4fbef6626648262f45c5442845321a8b1ce2ef58468563d4bd26aa5",
}
ARMS = tuple(train.WIDTHS)
METHODS = ("history", "photo", "context", *ARMS, *(k + "_fixed" for k in ARMS))


def choose(row, boxes, x, models):
    available = bool(boxes)
    allowed = available and replay._free(row)
    old = row["photo"]["extra"]
    require(available == row["photo"]["ready"] and (allowed or not old))
    result = {}
    for name in ARMS:
        proposal = None
        passed = False
        if allowed:
            model = models[name]
            scores = train.rank.logits(model["model"], x)
            require(len(scores) == len(boxes) and np.isfinite(scores).all())
            k = int(scores.argmax())
            proposal = compact(boxes[k])
            passed = scores[k] > model["limit"] + train.fitter.LIMIT_EPS
        # In the controlled-volume comparison change the location only.
        # The calibrated arm cannot borrow the frozen comparison's decision.
        for key, value in (
            (name, proposal if passed else None),
            (name + "_fixed", (proposal or old) if old else None),
        ):
            result[key] = dict(
                ready=available, extra=value, total=row["current"] or value
            )
    return result


def revise(args, name, rows, models):
    saved = []
    for r, (source, boxes, x) in zip(
        rows, train.stream(args, name, PINS[name]), strict=True
    ):
        require(r["group"] == source["group"] and r["stamp"] == source["stamp"])
        choices = choose(r, boxes, x, models)
        r.update(choices)
        if name == "timeline":
            saved.append(boxes)
    print(name, len(rows), flush=True)
    return saved


def limits(rows, old, proposed, weights, previous):
    inventory = []
    for r, picks, boxes in zip(rows, old, proposed, strict=True):
        if not r["boxes"]:
            continue
        base = proposals(picks, weights)
        require(len(base) <= 40 and len(boxes) <= 40 and boxes[:20] == base[:20])

        def hits(batch):
            return [
                i for i, b in enumerate(batch) if compact(b) and _located(b, r["boxes"])
            ]

        inventory.append(
            dict(
                group=r["group"],
                event=r["event"],
                stamp=r["stamp"],
                lag=r["lag"],
                ready=bool(boxes),
                native=hits(base),
                mixed=hits(boxes),
                located={k: _located(r[k]["total"], r["boxes"]) for k in METHODS},
            )
        )
    before = previous["outcomes"]["mps"]["opportunity"]
    early = [r for r in inventory if 0 <= r["lag"] <= 60]
    require(len(early) == len(before) == 25 and len(inventory) == 226)
    for a, b in zip(early, before, strict=True):
        require(
            all(a[k] == b[k] for k in ("event", "stamp", "lag"))
            and bool(a["native"]) == b["both"]
        )
    return inventory


def burden(args, models, prior, reference):
    root, _, _, _, archive, previous, _ = args
    base = read(archive / "controls", "report", replay.CONTROL)
    streams, count = replay.controls.measure(
        replay.controls.source(root), archive, "mps", base["base"], base["forecasts"][0]
    )
    require(count == base["mps"] and set(streams) == set(COUNTS))
    peaks = read(previous / "peaks", "index", replay.PEAKS)
    for name, rows in streams.items():
        values = []
        for i, pin in enumerate(peaks["parts"][name]):
            block = read(previous / "peaks" / name, str(i * 96), pin)
            values.extend(item["scores"] for item in block)
        replay.process(rows, values, prior)
        require(_burden(rows, replay.METHODS) == reference["controls_by_group"][name])
        revise(args, name, rows, models)
    combined = [r for rows in streams.values() for r in rows]
    require(len(combined) == 7918)
    return {
        key: _burden(batch, METHODS)
        for key, batch in dict(streams, all=combined).items()
    }


def run(args, early):
    root, encoded, site, micro, archive, previous, output = args
    card = read(output, "models", MODEL)
    require(card["policy"] == train.policy() and card["development_only"] is True)
    models = card["models"]
    original = read(previous, "evaluation", EVALUATION)
    prior = read(previous, "rank", replay.MODEL)
    require(
        original["model"] == replay.MODEL
        and prior["code"] == code("fire_plume_context", "fire_plume_context_fit")
    )
    initial, _, records, native = replay._run(
        root, encoded, site, early, micro, archive, prior["arms"], "mps"
    )
    require(initial == original["initial"])
    proposals_by_split = {
        name: revise(args, name, batch, models) for name, batch in records.items()
    }
    metrics = evaluate(records, METHODS)
    controls = burden(args, models, prior["arms"], original)
    for segment in (metrics["days"], metrics["before"], *controls.values()):
        require(
            all(
                segment["methods"][name + "_fixed"] == segment["methods"]["photo"]
                for name in ARMS
            )
        )
    inventory = limits(
        records["timeline"],
        native,
        proposals_by_split["timeline"],
        read(previous, "residual", WEIGHTS)["model"],
        read(previous, "residual-evaluation", BASELINE),
    )
    print(
        "evaluation",
        seal(
            output / "evaluation.json",
            dict(
                acceptance=False,
                field_evidence=False,
                inputs=PINS,
                model=MODEL,
                baseline=BASELINE,
                code=code("fire_plume_scale_assess"),
                metrics=metrics,
                controls=controls,
                inventory=inventory,
            ),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    paths(parser)
    parser.add_argument("early", type=Path)
    opts = vars(parser.parse_args())
    early = opts.pop("early")
    run(tuple(opts.values()), early)
