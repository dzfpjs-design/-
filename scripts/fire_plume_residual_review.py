"""Show previously hidden geometry improvements without counting detections."""

import argparse
from pathlib import Path

from scripts import fire_plume_residual as geometry
from scripts.fire_plume_context_review import (
    EVALUATION,
    cards,
    render,
    store,
    require,
    station,
    _located,
    _overlap,
)


def corrections(root, encoded, folder, micro, archive):
    """Only after inference, inspect newly reachable positions under fixed scores."""

    load = geometry.read
    report = load(
        folder,
        "residual-evaluation",
        "f3386a30136f6f546880109d3187513433cc12653e8e8045030d073a36199084",
    )
    require(report["source"] == EVALUATION and report["acceptance"] is False)
    result = load(folder, "evaluation", EVALUATION)
    weights = load(folder, "residual", report["weights"])
    require(
        weights["code"]
        == geometry.fit.code(
            "fire_plume_residual", "fire_plume_context_fit", "fire_plume_context"
        )
    )
    scorer = load(folder, "rank", result["model"])["arms"]["photo"]
    rows = geometry.fit.report.datasets(root, encoded)["timeline"][1]
    picks = geometry.fit.scores_for("timeline", rows, micro, archive)["monitor"]
    where = {(v["group"], v["stamp"]): i for i, v in enumerate(rows)}
    earlier = result["coverage"]["cases"]
    indexed = cards(root, encoded, folder, keyed=True)
    gains = []
    for y, change in zip(
        earlier, report["outcomes"]["mps"]["opportunity"], strict=True
    ):
        require(
            (y["event"], y["stamp"], y["lag"])
            == (change["event"], change["stamp"], change["lag"])
        )
        if change["original"] or not change["both"]:
            continue
        key = y["group"], y["stamp"]
        case = indexed[key]
        require(y["truth"] == [case["truth"]] and case["view"] == station(y["group"]))
        pool = picks[where[key]]
        before = geometry.fit.positions(pool)
        shifts = geometry.estimate(weights["model"], pool)
        scores = geometry.rank.logits(scorer["model"], geometry.design(pool))
        for order, k in enumerate(
            sorted(range(len(before)), key=lambda j: -scores[j]), start=1
        ):
            if not geometry.compact(before[k]):
                continue
            after = geometry.apply(before[k], shifts[k])
            if not _located(after, y["truth"]):
                continue
            require(
                not _located(before[k], y["truth"])
                and scores[k] < scorer["limit"]
                and not case["choices"]["photo"]
                and not case["choices"]["context"]
            )
            case.update(
                rank=order,
                original=before[k],
                corrected=after,
                overlap_before=float(_overlap(before[k], case["truth"])[0]),
                overlap_after=float(_overlap(after, case["truth"])[0]),
            )
            gains.append(case)
            break
        else:
            raise ValueError("Inconsistent correction")
    require(gains)
    return gains


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "encoded", "folder", "micro", "archive"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    examples = corrections(**vars(args))
    print(
        [
            (
                r["date"],
                r["rank"],
                round(r["overlap_before"], 3),
                round(r["overlap_after"], 3),
            )
            for r in examples
        ]
    )
    print(store(args.folder / "修框前后对照.html", render(examples, paired=True)))
