"""Retain whole original AHI components when independent supplemental ranges bridge them."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_ahi_background as background, fire_ahi_groups as prior, fire_cluster_eval as clusters

EARLIER = "d12bf9af056832d2e1c6dd11632eef5d2d4fed36da45275392bb20b71bc13a09"


def neighbours(node):
    t, x, y = node
    for dt in (-10, 0, 10):
        for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
            yield t + dt, x + dx, y + dy


def partition(original, expanded):
    """One day, one grid, one branch. Ranges have no independent dispatch authority."""
    if not original <= expanded:
        raise ValueError("An original alert disappeared")
    roots = clusters.groups(original)
    owners = {pt: min(group) for group in roots for pt in group}
    ranges = []
    for component in clusters.groups(expanded - original):
        touched = {owners[n] for pt in component for n in neighbours(pt) if n in owners}
        # Decide on the whole connected extension, not the first pixel reached by a flood.
        kind = "review" if not touched else "attached" if len(touched) == 1 else "shared"
        ranges.append(dict(kind=kind, contacts=sorted(touched), cells=sorted(component)))
    return dict(original=[dict(anchor=min(group), cells=sorted(group)) for group in roots],
                supplemental=ranges)


def metrics(truth, original, expanded, plan):
    """Evaluate the sealed layer with exact same-slot one-to-one matching."""
    if not truth or plan != partition(original, expanded):
        raise ValueError("Unverified layer or missing reference")
    components = clusters.groups(truth)
    cores = {r["anchor"]: set(r["cells"]) for r in plan["original"]}
    attached = {k: v.copy() for k, v in cores.items()}
    by_kind = {name: [] for name in ("attached", "shared", "review")}
    for item in plan["supplemental"]:
        cells = set(item["cells"])
        by_kind[item["kind"]].append(cells)
        if item["kind"] == "attached":
            attached[item["contacts"][0]].update(cells)
    initial = list(cores.values())
    attributed = list(attached.values())
    merged = clusters.groups(expanded)
    matches, _ = clusters.pair(components, initial)
    unavailable = set(matches.values())
    unpaired = [group for i, group in enumerate(components) if i not in matches]

    def compare(groups):
        # In addition to maximum matching, lock every original reference-to-alert
        # pair and count only additional matches using the still-free components.
        if any(not components[i] & groups[j] for i, j in matches.items()):
            raise ValueError("Lost an original reference match")
        vacant = [group for j, group in enumerate(groups) if j not in unavailable]
        new, _ = clusters.pair(unpaired, vacant)
        return dict(maximum=len(clusters.pair(components, groups)[0]),
                    keeping_pairs=len(matches) + len(new))

    return dict(
        reference=len(components), original_alerts=len(cores), original_matches=len(matches),
        merged_alerts=len(merged), merged_matches=len(clusters.pair(components, merged)[0]),
        attributed=compare(attributed), including_review=compare(attributed + by_kind["review"]),
        layers={name: dict(components=len(groups), positions=sum(map(len, groups)),
                           supported=sum(len(group & truth) for group in groups))
                for name, groups in by_kind.items()})


def read(file, pin):
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Prior replay was altered")
    record = json.loads(raw)
    if record["field_evidence"] or record["acceptance"]:
        raise ValueError("Require offline predictions only")
    return record


def run(directory, output):
    if output.is_symlink() or output.stat().st_mode & 0o077:
        raise ValueError("Require private output")
    forecasts = read(output / "predictions.json", prior.PREDICTIONS)["cases"]
    layers, windows = {}, {}
    for day, box, passes in background.polar.CASES:
        windows[day] = []
        by_name = {}
        for platform, first, last, slots in passes:
            if day != "2020-01-04" and platform != "Terra":
                continue
            item = forecasts[platform]
            if item["day"] != day or list(slots) != item["slots"] or list(box) != item["box"]:
                raise ValueError("Wrong archive identity")
            minute = clusters._minute(slots[-1])
            windows[day].append((box, platform, first, last, slots[-1], minute))
            frames = {(x, y): row for x, y, row in item["cells"]}
            for name, pixels in background.masks(frames).items():
                by_name.setdefault(name, set()).update((minute, *p) for p in pixels)
        layers[day] = {
            branch: (by_name[branch], by_name[supplement], partition(by_name[branch], by_name[supplement]))
            for branch, supplement in (("current", "with_screen"), ("continuous", "screened_continuous"))
        }
    pin = background.freeze(output / "identity-layers.json", dict(
        prediction=prior.PREDICTIONS, source=sha256(Path(__file__).read_bytes()).hexdigest(),
        days={day: {name: item[2] for name, item in both.items()} for day, both in layers.items()},
        field_evidence=False, acceptance=False))
    # Only now read comparison results, FIRMS locations and scan-line clocks.
    old = read(output / "groups.json", EARLIER)
    if old["prediction"] != prior.PREDICTIONS:
        raise ValueError("Wrong comparison baseline")
    results = {}
    for day, phases in windows.items():
        refs = set()
        for box, platform, first, last, slot, minute in phases:
            base, images = background.scans(directory, day, box, [slot])
            cells = background.reference(directory, day, platform, first, last, box, base, images[slot][0])
            refs.update((minute, *p) for p in cells)
        results[day] = {}
        for branch, values in layers[day].items():
            report = metrics(refs, *values)
            expected = old["results"][day][branch]
            if (report["original_matches"] != expected["original"]["matched"] or
                    report["merged_matches"] != expected["expanded"]["matched"] or
                    report["reference"] != expected["original"]["reference"]):
                raise ValueError("Mismatched reference footprint")
            results[day][branch] = report
    return background.freeze(output / "identity.json", dict(
        layers=pin, comparison=EARLIER, results=results,
        field_evidence=False, acceptance=False, independent_incidents=None))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
