"""Review demand and camera-group controls for the fixed single-image candidates."""

import argparse
import json
from pathlib import Path

from scripts import fire_still_assess as assess
from scripts import fire_crop_localization as loc
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

DAYS = "fee6b0df28a876a3d1bc97ed612d389a99bd9c381dcd760f3f74c77dfc714511"


def demand(rows, arm):
    observations = [
        dict(r, reported=bool(r["base"] or r["proposals"].get(arm))) for r in rows
    ]
    episodes = loc.episodes(observations)
    return dict(
        frames=sum(r["reported"] for r in observations),
        added=sum(r["reported"] and not r["base"] for r in observations),
        periods=len(episodes),
        new_periods=sum(not p["had_base"] for p in episodes),
    )


def observations(root, folder, parts):
    proposals = json.loads(read(folder / "连续互证/predictions.json", DAYS))
    strict = json.loads(read(folder / "严格互证.json", assess.STRICT))
    seen = set()
    rows = []
    for split in ("watch", "clear"):
        images = loc.read(root, loc.SOURCES[split][1])
        records = loc.read(root, loc.SOURCES[split][2])["records"]
        check(len(images) == len(records) == 1440)
        for image, old in zip(images, records, strict=True):
            key = image["digest"]
            check(
                key == old["key"]
                and key not in seen
                and old["group"] == image["group"]
                and old["stamp"] == image["stamp"]
                and (not old["alarm"] or old["dual"])
            )
            seen.add(key)
            rows.append(
                dict(
                    key=key,
                    group=old["group"],
                    stamp=old["stamp"],
                    base=bool(old["dual"]),
                    proposals=assess.decide(
                        parts[split][key], proposals[key], strict[key]
                    ),
                )
            )
    check(seen == proposals.keys())
    return rows


def watch(root, folder, parts):
    rows = observations(root, folder, parts)
    result = {arm: demand(rows, arm) for arm in ("existing", *assess.ARMS)}
    check(result["existing"] == dict(frames=53, added=0, periods=9, new_periods=0))
    return result


def controls(root, parts):
    """Pre-annotation frames remain unknown. Do not infer fire-free truth."""
    all_images = {**parts["context"], **parts["reset"]}
    groups = {}
    for part in ("timeline", "fresh", "extra"):
        _, items, _, marks = loc.SOURCES[part]
        for row, truth in zip(
            loc.read(root, items), loc.read(root, marks), strict=True
        ):
            sig = row["digest"]
            check(sig == truth["digest"] and sig in all_images)
            group = groups.setdefault(row["group"], [[], []])
            hit = all_images[sig]["prompt"]
            if truth["box_status"] == "pre_onset" and truth["t"] <= -300:
                group[0].append(hit)
            elif truth["box_status"] in ("annotated", "multiple"):
                group[1].append((row["stamp"], hit))
    eligible = [(pre, sorted(marked)) for pre, marked in groups.values() if marked]
    pre = [a for a, b in eligible if a]
    return dict(
        views=len(eligible),
        with_earlier=len(pre),
        prompt_before=sum(any(a) for a in pre),
        frames=sum(len(a) for a in pre),
        prompt_frames=sum(sum(a) for a in pre),
        first_prompt_without_earlier=sum(
            v[0][1] and not any(a) for a, v in eligible if a
        ),
        verified_no_fire=False,
    )


def run(root, folder):
    parts, _ = assess.choices(folder)
    return freeze(
        folder / "连续负担.json",
        dict(
            pins=assess.PINS,
            consensus=DAYS,
            strict=assess.STRICT,
            watch=watch(root, folder, parts),
            earlier=controls(root, parts),
            verified_no_fire=False,
            field_evidence=False,
            acceptance=False,
        ),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("folder", type=Path)
    print(run(**vars(cli.parse_args())))
