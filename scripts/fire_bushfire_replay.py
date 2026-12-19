"""Rebuild published HSD decisions before joining independent agency boundaries."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from scripts import fire_neighborhood_data as data
from scripts import fire_lagthermal_eval as raw
from scripts import fire_cluster_eval as cluster
from scripts.fire_occurrence_source import digest, publish

QUEUES = "db56babb339eb09200725f9d4d4e96c13376712d34c87a979e2007bbf712f8ad"
SOURCE = "802ff855377fa773c71419ead4892a694d974bb094759a69e5d1307267a2da9e"


def locations(rows, spec, base, labels):
    day, platform, _, first, last = spec
    found = defaultdict(list)
    for r in rows:
        if (
            r[5] != day
            or r[7] != platform
            or not first <= r[6] <= last
            or r[14] != "0"
            or not 30 <= float(r[9]) <= 100
        ):
            continue
        lat, lon = map(float, r[:2])
        key = data.grid_cell(base.projection, lat, lon)
        x, y = key
        left, right, top, bottom = data.AREA
        if not (left <= x <= right and top <= y <= bottom):
            continue
        stamp = datetime.strptime(day + r[6], "%Y-%m-%d%H%M").replace(
            tzinfo=timezone.utc
        )
        found[key].append(
            dict(
                lat=lat,
                lon=lon,
                at=int(stamp.timestamp()),
                mw=float(r[12]),
                confidence=int(r[9]),
                scan=float(r[3]),
                track=float(r[4]),
            )
        )
    if set(found) != set(labels):
        raise ValueError("Polar grid mismatch")
    for k, points in found.items():
        if Counter((int(t.timestamp()), w) for t, w in labels[k]) != Counter(
            (p["at"], p["mw"]) for p in points
        ) or len(set((p["at"], p["lat"], p["lon"]) for p in points)) != len(points):
            raise ValueError("Repeated or unaccounted polar point")
    return found


def groups(cells):
    return cluster.groups(data.prior._regions(cells))


def support(references, signals):
    """Return only the intersecting cells of the assigned signal component."""
    alerts = groups(signals)
    pairs, _ = cluster.pair(references, alerts)
    return {
        i: {(x, y) for _, x, y in references[i] & alerts[j]} for i, j in pairs.items()
    }


def rolling(base, scans):
    # Historical diagnostics only. Include primary anomalies in the two
    # previous scans, without calling them contemporary detections.
    left, right, top, bottom = data.AREA
    history = defaultdict(list)
    for slot, scan in list(scans.items())[:-1]:
        for (x, y), (sw, lw) in scan[1].items():
            if (
                left <= x <= right
                and top <= y <= bottom
                and sw >= 310
                and sw - lw >= 10
            ):
                if data.prior._frame(base, scan, x, y)["anomaly"] is True:
                    history[(x, y)].append(slot)
    return history


def run_day(paths, spec, receipt):
    day, platform, slots, _, _ = spec
    base, scans = raw.read(paths, spec)
    active, old, count = data.baseline(base, scans, data.AREA)
    history = rolling(base, scans)
    selected = list(map(tuple, receipt["picks"]["guarded"]))
    queue = set(selected)
    if (
        len(queue) != len(selected)
        or len(queue) != len(old)
        or queue & active
        or day != receipt["day"]
        or count != receipt["eligible"]
        or len(active) != receipt["primary"]["cells"]
    ):
        raise ValueError("Changed predictions or review budget")
    labels, _, _ = data.controls(paths[0], paths[1], spec, base, scans)
    found = locations(data._extra_firms(paths[0], False), spec, base, labels)
    refs = groups(labels)
    primary = support(refs, active)
    combined = support(refs, active | queue)
    prior = support(refs, active | set(history))
    expected = receipt["primary"]["groups"]
    extra = receipt["methods"]["guarded"]
    if (
        len(refs) != expected["reference"]
        or len(primary) != expected["matched"]
        or len(combined) != extra["combined"]
        or len(queue & labels.keys()) != extra["exact"]
    ):
        raise ValueError("Historical pairing changed")
    stamps = scans[slots[-1]][0]
    cloud = data.cloud_at(paths[0], paths[2], spec)
    parts = []
    for i, region in enumerate(refs):
        cells = []
        for _, x, y in sorted(region):
            coord = (x, y)
            lat, lon, radius = data.prior.replay._geometry(base, x, y)
            sample = stamps[y][0]
            cells.append(
                dict(
                    x=x,
                    y=y,
                    lat=lat,
                    lon=lon,
                    radius=radius,
                    cloud=cloud(lat, lon),
                    scan=int(sample.timestamp()),
                    raw=found[coord],
                    main=coord in active,
                    review=coord in queue,
                    history=history.get(coord, []),
                    primary_pair=coord in primary.get(i, ()),
                    combined_pair=coord in combined.get(i, ()),
                    rolling_pair=coord in prior.get(i, ()),
                )
            )
        parts.append(dict(anchor=min((v["x"], v["y"]) for v in cells), cells=cells))
    return dict(
        day=day,
        satellite=platform,
        scans=list(slots),
        primary=sorted(active),
        review=selected,
        earlier=[(x, y, v) for (x, y), v in sorted(history.items())],
        parts=parts,
    )


def run(archive, out):
    paths = tuple(
        archive / sub for sub in ("邻域评估", "交叉核验", "云量与对照", "弱热源实测")
    )
    proofs = [
        (paths[0] / "independent" / (spec[0] + ".review.json")).read_bytes()
        for spec in data.HOLDOUT
    ]
    if digest(b"".join(proofs)) != QUEUES:
        raise ValueError("Wrong historical study")
    out.mkdir(parents=True, mode=0o700, exist_ok=True)
    index = {}
    for spec, proof in zip(data.HOLDOUT, proofs, strict=True):
        name = spec[0] + ".json"
        if not (out / name).exists():
            publish(out / name, run_day(paths, spec, json.loads(proof)))
        index[name] = digest((out / name).read_bytes())
        print(name, index[name][:8], flush=True)
    publish(out / "manifest.json", index)
    stamp = digest((out / "manifest.json").read_bytes())
    print("snapshot", stamp, flush=True)
    if stamp != SOURCE:
        raise ValueError("Observation snapshot changed")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for key in ("archive", "out"):
        parser.add_argument(key, type=Path)
    run(**vars(parser.parse_args()))
