"""Account for same-fire spatial expansion and offshore controls on the opened AHI-8 replay."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_ahi_background as experiment, fire_cluster_eval as clusters
from scripts import fire_cloud_sources as geography


PREDICTIONS = "d1b71c952953790d5142a973b4c960ba36bb71835890fde7aeba87412dfaa8c3"
OFFSHORE = (3231, 3267, 4583, 4619)


def compare(truth, before, after):
    """Keep a reference group once across adjacent scans. Never count near misses as hits."""
    if not truth or not before <= after:
        raise ValueError("Require real references and preserve all existing detections")
    targets = clusters.groups(truth)
    fresh = [g for g in clusters.groups(after) if not g & before]
    added = after - before
    first = []
    for target in targets:
        old = [t for t, *_ in target & before]
        new = [t for t, *_ in target & after]
        if old and min(new) < min(old):
            first.append(min(old) - min(new))
    return dict(
        original=clusters.score(truth, before),
        expanded=clusters.score(truth, after),
        newly_touched=sum(bool(g & after) and not g & before for g in targets),
        earlier_by_minutes=sorted(first),
        added_positions=len(added),
        new_components=len(fresh),
        new_component_positions=sum(map(len, fresh)),
        new_components_touching_reference=sum(bool(g & truth) for g in fresh),
        supported_positions=len(added & truth),
    )


def run(directory, clouds, output):
    locked = (output / "predictions.json").read_bytes()
    if sha256(locked).hexdigest() != PREDICTIONS:
        raise ValueError("Predictions were changed")
    records = json.loads(locked)
    if records["acceptance"] or records["field_evidence"]:
        raise ValueError("This is an offline replay only")
    coast = geography.east_coast(clouds, False)
    experiments = {}
    for day, box, passes in experiment.polar.CASES:
        plans = [p for p in passes if day == "2020-01-04" or p[0] == "Terra"]
        base, images = experiment.scans(directory, day, OFFSHORE, {s for *_, slots in plans for s in slots})
        for x in range(OFFSHORE[0], OFFSHORE[1]+1):
            for y in range(OFFSHORE[2], OFFSHORE[3]+1):
                lat, lon = base.coordinates(x, y)
                if lon - coast(lat) < .5:
                    raise ValueError("Control area is too close to shore")
        sea, refs, all_layers = {}, set(), {}
        for key, first, last, slots in plans:
            sample = records["cases"][key]
            if sample["day"] != day or sample["slots"] != list(slots) or sample["box"] != list(box):
                raise ValueError("Scan mismatch")
            water = experiment.predict(base, images, slots, OFFSHORE)
            counts = {name: len(active) for name, active in experiment.masks(water).items()}
            counts.update(cells=len(water), usable=sum(r["original"] == "usable" for r in water.values()))
            sea[key] = counts
            # Read the original row clocks. Do not substitute the offshore row times.
            _, center = experiment.scans(directory, day, box, [slots[-1]])
            truth = experiment.reference(directory, day, key, first, last, box, base, center[slots[-1]][0])
            minute = clusters._minute(slots[-1])
            refs.update((minute, x, y) for x, y in truth)
            predictions = {(x, y): row for x, y, row in sample["cells"]}
            for name, layer in experiment.masks(predictions).items():
                all_layers.setdefault(name, set()).update((minute, x, y) for x, y in layer)
        experiments[day] = dict(
            offshore=sea,
            current=compare(refs, all_layers["current"], all_layers["with_screen"]),
            continuous=compare(refs, all_layers["continuous"], all_layers["screened_continuous"]),
        )
    return experiment.freeze(output / "groups.json", dict(
        prediction=PREDICTIONS, results=experiments, acceptance=False,
        source=sha256(Path(__file__).read_bytes()).hexdigest(), field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
