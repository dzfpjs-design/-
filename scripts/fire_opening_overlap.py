"""Account for dates, camera-days and exact files seen during preceding French diagnostics."""

import argparse
from pathlib import Path
from scripts import fire_projectx_clock as clock, fire_french_opening as french
from scripts.fire_blind_infer import check, freeze
from scripts import fire_opening_score as score

OLD = "e3892ae81eac56873a5205926358dee40e081384ca868fa3e9c24f4f20150761"
LATER = "8ed5730e135044c01135d4e2360eb585c3ed3c414545b1ac212489df2c7ac40f"


def previous(root):
    known = clock.read(root / "外部烟羽/inputs.json", OLD)
    later = clock.read(root / "追加日期/inputs.json", LATER)
    rows = []
    for r in known:
        rows.extend((item["file"], item["sha256"]) for item in [r, *r["history"]])
    rows.extend((r["file"], r["digest"]) for r in later)
    check(len(rows) == 443)
    return [(french.clock(Path(file).stem), key) for file, key in rows]


def overlap(groups, known):
    hashes = {h for _, h in known}
    dates = {d for (_, d, _), _ in known}
    camera_days = {(cam, d) for (cam, d, _), _ in known}
    exposures = {t for t, _ in known}
    retained = [v for v in groups if not v["excluded"]]
    days = {v["day"] for v in retained}
    prior = set()
    counts = dict(exact=0, same_capture=0, camera_days=0)
    for row in retained:
        pair = (row["camera"], row["day"])
        counts["camera_days"] += int(pair in camera_days)
        if row["day"] in dates:
            prior.add(row["key"])
        for f in row["frames"]:
            if "repeat_of" in f:
                continue
            stamp = pair + (f["stamp"],)
            counts["same_capture"] += int(stamp in exposures)
            counts["exact"] += int(f["sha256"] in hashes)
            if f["sha256"] in hashes or stamp in exposures:
                prior.add(row["key"])
    counts.update(
        dates=len(days & dates), prior_views=len(prior), unique_dates=len(days - dates)
    )
    return counts, {v["key"] for v in retained} - prior


def run(root, out):
    inv = french.read(out / "法国", "inventory", french.INVENTORY)
    counts, remaining = overlap(inv["groups"], previous(root))
    views = score.french_views(
        out / "法国", score.load(out / "法国", out / "法国判读", "france")
    )
    group = [v for v in views if v["key"] in remaining]
    check(len(group) == len(remaining))
    report = score.compare_views(group) if group else None
    freeze(
        out / "日期复核.json",
        dict(
            known=[OLD, LATER],
            source=french.INVENTORY,
            counts=counts,
            remaining=len(remaining),
            comparison=report,
            acceptance=False,
            field_evidence=False,
            independent_fires=None,
        ),
    )
    print(counts, len(remaining))
    if report:
        for arm in ("temporal", "assisted"):
            row = report["results"][arm]
            print(arm, row["precise"], row["no_prior"], row["initial"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.root, args.out)
