"""Retrospective attribution of already paired polar/AHI cells to agency footprints.

State ID, date support, component pairing, and a fire confirmed in the field
are distinct. Boundaries never enter the AHI model, primary or review queues.
"""

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
import math
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts import fire_bushfire_replay as replay
from scripts import fire_bushfire_sources as archive
from scripts.fire_occurrence_source import digest, publish, verified_json

ZONE = ZoneInfo("Australia/Sydney")
METHODS = ("primary", "two", "three", "combined", "rolling")


def local_date(seconds):
    return datetime.fromtimestamp(seconds, ZONE).date().isoformat()


def calendar(ms):
    return local_date(ms / 1000) if ms is not None else None


def entry(state, r, *, season=2019):
    if state == "nsw":
        if r["FireYear"] != season * 100 + (season + 1) % 100 or r["FireType"] not in (1, 2):
            raise ValueError("Unexpected NSW season or fire type")
        key = number = (r["FireNo"] or "").strip()
        title = r["FireName"]
        wild = r["FireType"] == 1
        start = calendar(r["StartDate"])
        end = calendar(r["EndDate"])
        ha = r["AreaHa"]
    elif state == "vic":
        if (
            r["SEASON"] != season + 1
            or r["FIRETYPE"] != "Bushfire"
            or r["UC_DATE"] is not None
            or r["EVENT_ID"] is not None
            or r["OPS_ID"] is not None
        ):
            raise ValueError("Changed Victoria registration fields")
        key = (r["FIREKEY"] or "").strip()
        number = (r["FIRE_NO"] or "").strip()
        title = r["NAME"]
        wild = True
        start = datetime.strptime(str(r["START_DATE_INT"]), "%Y%m%d").date().isoformat()
        end = None
        ha = r["AREA_HA"]
    else:
        raise ValueError("Unknown authority")
    identifier = state + "-" + key if key and number else None
    return dict(
        uid=identifier,
        number=number,
        name=title,
        start=start,
        end=end,
        wild=wild,
        complex="complex" in (title or "").casefold(),
        ha=ha,
    )


def polygon(raw):
    """Require both GEOS repairs to agree, never fill internal unburned islands."""
    import shapely
    from shapely.geometry import shape

    original = shape(raw)
    if original.geom_type not in ("Polygon", "MultiPolygon") or original.is_empty:
        raise ValueError("Expected polygon")
    if original.is_valid:
        return original, False
    poly = shapely.make_valid(original, method="structure", keep_collapsed=False)
    lines = shapely.make_valid(original, method="linework")
    if (
        not poly.is_valid
        or poly.is_empty
        or poly.geom_type not in ("Polygon", "MultiPolygon")
        or poly.symmetric_difference(lines).area > 1e-13
    ):
        raise ValueError("Boundary repairs disagree")
    return poly, True


class Inventory:
    def __init__(self, features, *, parse=entry):
        import shapely
        from pyproj import Geod

        self.shapes = []
        self.entries = []
        self.cases = {}
        self.geod = Geod(ellps="WGS84")
        for state, f in features:
            a = parse(state, f["properties"])
            shape, repaired = polygon(f["geometry"])
            area = (
                abs(
                    self.geod.geometry_area_perimeter(shapely.orient_polygons(shape))[0]
                )
                / 10000
            )
            if a["uid"]:
                record = {k: v for k, v in a.items() if k != "ha"}
                if self.cases.setdefault(a["uid"], record) != record:
                    raise ValueError("One fire key has inconsistent attributes")
            good = bool(a["ha"] and abs(area / a["ha"] - 1) <= 0.05)
            self.entries.append(
                dict(
                    a,
                    area_ok=good,
                    repaired=repaired,
                    feature=state + str(f["properties"]["OBJECTID"]),
                )
            )
            self.shapes.append(shape)
        self.index = shapely.STRtree(self.shapes)

    def locate(self, p):
        import shapely

        pt = shapely.Point(p["lon"], p["lat"])
        indexes = sorted(self.index.query(pt, predicate="intersects"))
        hits = [self.entries[i] for i in indexes]
        result = dict(
            p,
            features=[h["feature"] for h in hits],
            keys=sorted({h["uid"] for h in hits if h["uid"]}),
            repaired=any(h["repaired"] for h in hits),
            uid=None,
            edge=None,
        )
        # A point on a boundary is not assigned by arbitrary record order.
        if not hits:
            return dict(result, status="outside")
        if any(not self.shapes[i].contains(pt) for i in indexes):
            return dict(result, status="boundary")
        if len(hits) > 1 and (
            any(not h["uid"] for h in hits) or len(result["keys"]) != 1
        ):
            return dict(result, status="overlap")
        h = hits[0]
        if not h["uid"]:
            return dict(result, status="no_id")
        if not h["wild"]:
            return dict(result, status="planned")
        if h["complex"]:
            return dict(result, status="complex")
        if not all(r["area_ok"] for r in hits):
            return dict(result, status="area")
        when = local_date(p["at"])
        if not h["start"] or (h["end"] and h["end"] < h["start"]):
            return dict(result, status="bad_date")
        if when < h["start"] or (h["end"] and when > h["end"]):
            return dict(result, status="date_mismatch")
        if when in (h["start"], h["end"]):
            return dict(result, status="boundary_day")
        # Conservative sensitivity indicator only: an outer circle enclosing
        # the scan/track footprint, tested against the original polygon.
        radius = math.hypot(p["scan"], p["track"]) * 500
        from pyproj import Transformer

        project = Transformer.from_crs(
            4326, 32755 if p["lon"] < 150 else 32756, always_xy=True
        )
        projected = shapely.transform(
            self.shapes[indexes[0]], project.transform, interleaved=False
        )
        m = projected.boundary.distance(
            shapely.Point(*project.transform(p["lon"], p["lat"]))
        )
        return dict(
            result,
            uid=h["uid"],
            edge=m <= radius,
            status="within_dates" if h["end"] else "open_end",
        )


def component(cells):
    points = [r for c in cells for r in c["raw"]]
    if not points:
        raise ValueError("Empty reference")
    unique = {r["uid"] for r in points}
    reasons = {r["status"] for r in points}
    uid = next(iter(unique)) if len(unique) == 1 and None not in unique else None
    status = next(iter(reasons)) if len(reasons) == 1 else "mixed"
    if not uid and status in ("within_dates", "open_end"):
        status = "mixed"
    if len(reasons) > 1 and uid:
        raise ValueError("Inconsistent dates within an identified component")
    return dict(
        uid=uid,
        status=status,
        raw=len(points),
        edge=any(p["edge"] for p in points),
        repaired=any(p["repaired"] for p in points),
        n=len(cells),
        primary=any(c["primary_pair"] for c in cells),
        combined=any(c["combined_pair"] for c in cells),
        rolling=any(c["rolling_pair"] for c in cells),
        earlier=any(c["history"] for c in cells),
    )


def persistence(scene, counts):
    """Rebuild one-to-one matches independently at each observation depth."""
    slots = scene["scans"]
    times = [datetime.strptime(slot, "%H%M") for slot in slots]
    if len(times) != 3 or any(
        (b - a).total_seconds() != 600 for a, b in zip(times, times[1:])
    ):
        raise ValueError("Broken scan sequence")
    previous = {slot: set() for slot in slots[:-1]}
    for x, y, hits in scene["earlier"]:
        for slot in hits:
            if slot not in previous or (x, y) in previous[slot]:
                raise ValueError("Invalid history")
            previous[slot].add((x, y))
    parts = scene["parts"]
    refs = replay.groups({(c["x"], c["y"]) for item in parts for c in item["cells"]})
    for region, item in zip(refs, parts, strict=True):
        if {(x, y) for _, x, y in region} != {(c["x"], c["y"]) for c in item["cells"]}:
            raise ValueError("Historical grouping changed")
    hits = set(map(tuple, scene["primary"]))
    for name, slot in (("two", slots[1]), ("three", slots[0])):
        hits.intersection_update(previous[slot])
        assigned = replay.support(refs, hits)
        counts[name + "_cells"] += len(hits)
        counts[name] += len(assigned)
        for i, item in enumerate(parts):
            item[name] = i in assigned


def annotate(scenes, inventory):
    counts = Counter()
    for scene in scenes:
        persistence(scene, counts)
        counts["budget"] += len(scene["review"])
        counts["primary_cells"] += len(scene["primary"])
        current = set(map(tuple, scene["primary"]))
        counts["additional_history_cells"] += len(
            {(x, y) for x, y, _ in scene["earlier"]} - current
        )
        for item in scene["parts"]:
            for cell in item["cells"]:
                for p in cell["raw"]:
                    if abs(cell["scan"] - p["at"]) > 360 or any(
                        not lo <= p[k] <= hi
                        for k, lo, hi in (
                            ("lat", archive.REGION[1], archive.REGION[3]),
                            ("lon", archive.REGION[0], archive.REGION[2]),
                        )
                    ):
                        raise ValueError("Outside registered spatiotemporal window")
                cell["raw"] = [inventory.locate(p) for p in cell["raw"]]
                counts["review_cells"] += int(cell["review"])
                counts["cells"] += 1
            item.update(component(item["cells"]))
            counts.update(
                dict(
                    parts=1,
                    primary=int(item["primary"]),
                    combined=int(item["combined"]),
                    rolling=int(item["rolling"]),
                    raw=item["raw"],
                )
            )
    expected = dict(
        parts=550,
        cells=1156,
        raw=1763,
        primary=72,
        combined=165,
        budget=178,
        review_cells=97,
    )
    if any(counts[k] != v for k, v in expected.items()):
        raise ValueError("Historical totals changed")
    return counts


def by_fire(scenes, cases):
    table = defaultdict(lambda: defaultdict(list))
    for scene in scenes:
        for r in scene["parts"]:
            if r["uid"]:
                table[r["uid"]][scene["day"]].append(r)
    report = []
    for uid, days in sorted(table.items()):
        events = []
        for d, items in sorted(days.items()):
            events.append(
                dict(
                    day=d,
                    parts=len(items),
                    raw=sum(x["raw"] for x in items),
                    **{
                        m: sum(1 for x in items if x[m])
                        for m in (*METHODS, "edge", "repaired")
                    },
                )
            )
        report.append(dict(cases[uid], history=events))
    return report


def aggregate(events):
    return dict(
        ids=len(events),
        appearances=sum(len(c["history"]) for c in events),
        repeated=sum(len(c["history"]) > 1 for c in events),
        **{m: sum(any(d[m] for d in c["history"]) for c in events) for m in METHODS},
        **{
            "first_" + m: sum(bool(c["history"][0][m]) for c in events) for m in METHODS
        },
    )


def summarize(scenes, inventory, counts):
    parts = [p for s in scenes for p in s["parts"]]
    points = [x for p in parts for c in p["cells"] for x in c["raw"]]
    events = by_fire(scenes, inventory.cases)
    stats = dict(
        original=counts,
        point_states=Counter(x["status"] for x in points),
        paired_change=dict(
            lost=sum(p["primary"] and not p["combined"] for p in parts),
            gained=sum(not p["primary"] and p["combined"] for p in parts),
        ),
        clusters=Counter(x["status"] for x in parts),
        eligible_ids=len(events),
        persistence_change=dict(
            lost=sum(p["primary"] and not p["three"] for p in parts),
            gained=sum(not p["primary"] and p["three"] for p in parts),
        ),
        repairs=sum(h["repaired"] for h in inventory.entries),
    )
    for title, closed in [("within_dates", True), ("open_end", False)]:
        sub = [c for c in events if bool(c["end"]) == closed]
        filtered = [p for p in parts if p["uid"] and p["status"] == title]
        clean = {p["uid"] for p in filtered if not p["edge"]}
        unaltered = {p["uid"] for p in filtered if not p["repaired"]}
        stats[title] = dict(
            aggregate(sub),
            groups=len(filtered),
            non_edge=len(clean),
            no_repair=len(unaltered),
            **{m + "_parts": sum(p[m] for p in filtered) for m in METHODS},
        )
    return stats, events


def observations(root):
    scan = root / "scans"
    index = verified_json(scan / "manifest.json", replay.SOURCE)
    if set(index) != {spec[0] + ".json" for spec in replay.data.HOLDOUT}:
        raise ValueError("Wrong evaluation dates")
    return [verified_json(scan / k, index[k]) for k in sorted(index)]


def run(root):
    inventory = Inventory(archive.records(root / "source"))
    scenes = observations(root)
    counts = annotate(scenes, inventory)
    stats, events = summarize(scenes, inventory, counts)
    path = root / "assessment.json"
    publish(
        path,
        dict(
            source=archive.PIN,
            observations=replay.SOURCE,
            summary=stats,
            events=events,
            scenes=scenes,
        ),
    )
    print(digest(path.read_bytes()))
    print(json.dumps(stats))


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    run(**vars(p.parse_args()))
