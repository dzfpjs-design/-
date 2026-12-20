"""Check the extra full-image policy on the two pre-existing continuous development days."""

import argparse
from pathlib import Path
from scripts import fire_canopy_policy as policy, fire_crop_localization as loc
from scripts.fire_blind_infer import check, freeze

DAYS = {
    "clear": "bb9de8e1331304abf5dc9f838116a83601570a96851dff16e883de8e8a3e7f9c",
    "watch": "e3c144649c7cc72a252e8c7383e8b437e0ec222b58f1b7c174f240cc1f5939c3",
}


def weak(primary, secondary):
    """Existing component score floors for a lead. No assumption of spatial agreement."""
    return primary >= 0.2 or (secondary is not None and secondary >= 0.5)


def measure(root):
    rows = []
    for p, pin in DAYS.items():
        candidates = policy.load(root, "raccoon", p, pin)
        full = {r["digest"]: r for r in candidates}
        archive = loc.read(root, loc.SOURCES[p][2])["records"]
        check(len(full) == len(candidates) == len(archive) == 1440)
        for old in archive:
            r = full[old["key"]]
            check(r["stamp"] == old["stamp"] and r["group"] == old["group"])
            hit = bool(r["boxes"] and r["boxes"][0][0] >= 0.5)
            base = bool(old["dual"])
            check(not old["alarm"] or base)
            rows.append(
                dict(
                    group=r["group"],
                    stamp=r["stamp"],
                    key=old["key"],
                    reported=base or hit,
                    assisted=base or (hit and weak(old["primary"], old["secondary"])),
                    base=base,
                )
            )
    check(len({r["key"] for r in rows}) == len(rows))
    old = loc.episodes([dict(r, reported=r["base"]) for r in rows])
    all_spans = loc.episodes(rows)
    check(sum(r["base"] for r in rows) == 53 and len(old) == 9)
    limited = [dict(r, reported=r["assisted"]) for r in rows]
    periods = loc.episodes(limited)
    return dict(
        limited=dict(
            total=sum(r["reported"] for r in limited),
            spans=len(periods),
            added_spans=sum(not r["had_base"] for r in periods),
        ),
        days=DAYS,
        frames=len(rows),
        baseline=53,
        baseline_spans=len(old),
        total=sum(r["reported"] for r in rows),
        spans=len(all_spans),
        added_spans=sum(not r["had_base"] for r in all_spans),
        added=[r["key"] for r in rows if r["reported"] and not r["base"]],
        field_evidence=False,
        acceptance=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = measure(args.root)
    freeze(args.output / "整图复核量.json", result)
    print(
        "Total, periods, new", result["total"], result["spans"], result["added_spans"]
    )
