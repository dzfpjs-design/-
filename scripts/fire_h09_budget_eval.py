"""After predictions have been sealed, join MODIS points and agency boundaries."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import os
from pathlib import Path

from scripts import fire_h09_budget_predict as process
from scripts import fire_h09_budget_states as states
from scripts import fire_bushfire as attribution
from scripts import fire_bushfire_replay as pairing
from scripts.fire_h09_budget_predict import source
from scripts.fire_occurrence_source import digest, publish, verified_json

METHODS = ("main", "less", "baseline", "more", "continuous")


def inventory(directory):
    rows = list(states.records(directory))
    variants = defaultdict(set)
    for state, f in rows:
        rec = attribution.entry(state, f["properties"], season=2023)
        if rec["uid"]:
            variants[rec["uid"]].add(tuple(v for k, v in rec.items() if k != "ha"))
    conflicts = {k for k, v in variants.items() if len(v) > 1}

    def parse(state, props):
        record = attribution.entry(state, props, season=2023)
        uid = record["uid"]
        record["uid"] = "2023-" + uid if uid and uid not in conflicts else None
        return record

    return attribution.Inventory(rows, parse=parse), len(conflicts)


def filter_points(row, points):
    # Clip each acquisition separately. Do not move points to a hotter slot.
    clock = row["clock"]
    selected = []
    for p in points:
        time = datetime.fromisoformat(clock[p["xy"][1] - source.data.AREA[2]])
        if abs(time.timestamp() - p["at"]) <= 360:
            selected.append(p)
    return selected


def identify(group, polar, registry):
    members = [registry.locate(p) for _, x, y in sorted(group) for p in polar[x, y]]
    ids = {p["uid"] for p in members}
    states = {p["status"] for p in members}
    status = next(iter(states)) if len(states) == 1 and len(ids) == 1 else "mixed"
    uid = members[0]["uid"] if status in ("within_dates", "open_end") else None
    return dict(uid=uid, status=status, raw=members, anchor=min(group)[1:])


def score_area(row, points, registry, box):
    primary = set(map(tuple, row["primary"]))
    original = list(map(tuple, row["original"]))
    extra = list(map(tuple, row["extra"]))
    if len(extra) > 1 or len(set(original + extra) | primary) != len(primary) + len(
        original
    ) + len(extra):
        raise ValueError("Repeated candidate")
    if any(not source.inside(xy, box) for xy in primary.union(original, extra)):
        raise ValueError("Queue outside registered grid")
    locations = defaultdict(list)
    fixed = set()
    for p in points:
        xy = p["xy"]
        if not source.inside(xy, box):
            continue
        if p["kind"] == 0 and p["confidence"] >= 30:
            locations[xy].append(p)
        elif p["kind"] == 2:
            fixed.add(xy)
    groups = pairing.groups(locations)
    parts = [identify(g, locations, registry) for g in groups]
    if len(primary) != len(row["primary"]) or any(
        n not in (1, 2, 3) for n in row["streaks"]
    ):
        raise ValueError("Invalid scan history")
    continuous = {
        tuple(xy)
        for xy, n in zip(row["primary"], row["streaks"], strict=True)
        if n == 3
    }
    metrics = {}
    for label, review in zip(
        METHODS, ([], original[:-1], original, original + extra, []), strict=True
    ):
        check = set(review)
        support = pairing.support(
            groups, continuous if label == "continuous" else primary | check
        )
        for i, part in enumerate(parts):
            part[label] = i in support
        metrics[label] = dict(
            positions=len(check),
            exact=len(check & locations.keys()),
            fixed=len(check & fixed),
            matched=len(support),
            eligible=sum(
                i in support and p["status"] == "within_dates"
                for i, p in enumerate(parts)
            ),
        )
    change = {}
    for label, first, last in (
        ("early", "continuous", "main"),
        ("tail", "less", "baseline"),
        ("additional", "baseline", "more"),
    ):
        change[label] = dict(
            gain=sum(p[last] and not p[first] for p in parts),
            loss=sum(not p[last] and p[first] for p in parts),
        )
    return dict(
        valid=row["valid"],
        primary=len(primary),
        continuous=len(continuous),
        early_exact=len((primary - continuous) & locations.keys()),
        responses=len(original),
        extra=len(extra),
        fallback=row["fallback"],
        recurring=row["recurring"],
        metrics=metrics,
        change=change,
        parts=parts,
        polar=len(locations),
        fixed=len(fixed),
        primary_fixed=len(primary & fixed),
        conflicts=len(fixed & locations.keys()),
    )


def summarize(rows):
    active = [r for r in rows if not r["missing"]]
    report = dict(
        planned=len(rows),
        processed=len(active),
        outside=sum(r["outside"] for r in active),
    )
    for zone in ("area", "ocean"):
        values = [r[zone] for r in active]
        parts = [p for v in values for p in v["parts"]]
        methods = {
            k: dict(sum_fields(v["metrics"][k] for v in values)) for k in METHODS
        }
        cases = defaultdict(set)
        for part in parts:
            if part["status"] == "within_dates":
                for k in METHODS:
                    if part[k]:
                        cases[k].add(part["uid"])
        for k in METHODS:
            methods[k]["ids"] = len(cases[k])
        report[zone] = dict(
            counts=sum_fields(
                {
                    k: v[k]
                    for k in (
                        "valid",
                        "primary",
                        "continuous",
                        "early_exact",
                        "responses",
                        "extra",
                        "fallback",
                        "recurring",
                        "polar",
                        "fixed",
                        "primary_fixed",
                        "conflicts",
                    )
                }
                for v in values
            ),
            sessions=len(values),
            empty=sum(not v["responses"] for v in values),
            filled_from_old=sum(bool(v["fallback"]) for v in values),
            raw=sum(len(p["raw"]) for p in parts),
            groups=len(parts),
            statuses=Counter(p["status"] for p in parts),
            ids=len({p["uid"] for p in parts if p["status"] == "within_dates"}),
            open_ids=len({p["uid"] for p in parts if p["status"] == "open_end"}),
            gained_ids=len(cases["more"] - cases["baseline"]),
            lost_ids=len(cases["baseline"] - cases["more"]),
            methods=methods,
            changes={
                k: dict(
                    sum_fields(v["change"][k] for v in values),
                    periods_gaining=sum(bool(v["change"][k]["gain"]) for v in values),
                )
                for k in ("tail", "additional", "early")
            },
        )
    return report


def sum_fields(items):
    counts = Counter()
    for t in items:
        counts.update(t)
    return dict(counts)


def sealed(root, scenes):
    folder = root / "blind"
    record = verified_json(folder / "manifest.json", process.PREDICTIONS)
    if record != {
        "plan": source.PLAN,
        "selection": source.SCENES,
        "sources": source.SOURCES,
        "model": process.MODEL,
        "files": record["files"],
    } or set(record["files"]) != {r["key"] for r in scenes}:
        raise ValueError("Different experiment or missing scene")
    predictions = {}
    for k, pin in record["files"].items():
        entry = verified_json(folder / (k + ".json"), pin)
        if k != entry["key"]:
            raise ValueError("Date substitution")
        predictions[k] = entry
    return predictions


def run(root):
    scenes = source.manifest(root)
    predictions = sealed(root, scenes)
    catalog = source.catalog(root)
    if source.draw(catalog) != scenes:
        raise ValueError("Scene draw changed")
    registry, conflicts = inventory(root / "states")
    rows = []
    for r in scenes:
        key = r["key"]
        pred = predictions[key]
        row = dict(r, missing=pred["missing"])
        if not pred["missing"]:
            before = catalog.get(key, [])
            points = filter_points(pred, before)
            row.update(
                outside=len(before) - len(points),
                area=score_area(pred["area"], points, registry, source.data.AREA),
                ocean=score_area(pred["ocean"], points, registry, source.data.WATER),
            )
        rows.append(row)
    groups = {
        label: summarize([r for r in rows if r[label]])
        for label in ("positive", "fixed")
    }
    path = root / "evaluation.json"
    publish(
        path,
        dict(
            states=states.PIN,
            conflicts=conflicts,
            predictions=process.PREDICTIONS,
            rows=rows,
            summary=groups,
        ),
    )
    print(digest(path.read_bytes()))
    for name, g in groups.items():
        print(
            name,
            g["processed"],
            g["area"]["groups"],
            g["area"]["ids"],
            g["area"]["methods"]["more"],
        )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    run(**vars(parser.parse_args()))
