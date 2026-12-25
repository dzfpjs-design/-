"""Test public incident linkage and preserve conflicting geography. No imagery or verdicts."""
from datetime import date
from pathlib import Path
import sys
from uuid import UUID

from scripts.fire_blind_infer import check, freeze
from scripts.fire_projectx_followup import load
from scripts.fire_projectx_followup_views import REGISTRY

FPA = "cd149a9d1718bb01475054a776467c052d654598e2df6a4779fe8e77542cd134"
MTBS = "2c258b2e148ac0bcce951c8bcc87f42520ca8a47fe50b90bf83962f36e5c3589"


def relation(geometry, longitude, latitude):
    """Position and distance from the reported point to the nearest edge, including holes."""
    from shapely.geometry import shape, Point
    from shapely.ops import transform
    from pyproj import Transformer

    check(-125 < longitude < -108 and 31 < latitude < 43)
    raw = shape(geometry)
    check(raw.geom_type in ("Polygon", "MultiPolygon") and raw.is_valid and not raw.is_empty)
    local = Transformer.from_crs(
        "EPSG:4326", f"+proj=aeqd +lat_0={latitude} +lon_0={longitude} +ellps=WGS84", always_xy=True
    )
    area = transform(local.transform, raw)
    check(area.is_valid)
    point = Point(0, 0)
    inside = area.contains(point)
    edge = point.distance(area.boundary)
    return dict(position="boundary" if area.touches(point) else "inside" if inside else "outside",
                distance_m=round(edge, 2))


def match(row, agency, annual):
    """Neither proximity nor a matching name can override different incident identifiers."""
    if not row["pair"]:
        return None
    pair = row["pair"]
    check(pair["id"] == agency["fod_id"] and pair["fpa"] == agency["fpa_id"])
    hits = [f for f in annual if f["irwinid"] and UUID(f["irwinid"]) == UUID(row["irwin"])]
    if not hits and not agency["mtbs_id"]:
        return None
    check(len(hits) == 1, "Nonunique incident or missing boundary identifier")
    item = hits[0]
    check(item["fire_id"] == agency["mtbs_id"] and item["fire_type"] == "Wildfire"
          and item["map_prog"] == "MTBS" and item["fire_id"].startswith(row["state"])
          and item["fire_name"].strip().casefold() == row["name"].strip().casefold()
          and int(date.fromisoformat(row["local"][:10]).strftime("%Y%m%d")) == item["ig_date"],
          "Unresolved source disagreement")
    return item


def same_attributes(properties, item):
    # JSON vs GeoJSON serialization on this server occasionally differs by one
    # floating-point step. Never round or relax a date, area, ID or name.
    return properties.keys() == item.keys() and all(
        abs(properties[key] - val) <= 1e-12 if key in ("latitude", "longitude")
        else properties[key] == val for key, val in item.items())


def sources(folder, pins):
    result = []
    for year in range(2017, 2021):
        name = f"{year}.json"
        page = load(folder / name, pins[name])
        check(not page.get("exceededTransferLimit"))
        for feature in page["features"]:
            item = feature["attributes"]
            check(item["year"] == year)
            result.append(item)
    check(len(result) == 487)
    return result


def run(folder, registry, dest):
    pins = load(folder / "pins.json", MTBS)
    fpa = load(folder / "fpa.json", FPA)
    rows = load(registry / "matches.json", REGISTRY)["records"]
    records = [f["attributes"] for name, pin in fpa.items()
               for f in load(registry / name, pin)["features"]]
    lookup = {item["fod_id"]: item for item in records}
    check(len(rows) == 49 and len(records) == len(lookup) == 2814)
    annual = sources(folder, pins)
    results = {}
    for row in rows:
        agency = lookup[row["pair"]["id"]] if row["pair"] else None
        item = match(row, agency, annual)
        if not item:
            continue
        name = item["fire_id"] + ".json"
        data = load(folder / name, pins[name])
        geometry, = data["features"]
        check(not data.get("exceededTransferLimit") and same_attributes(geometry["properties"], item))
        area = geometry["geometry"]
        results[row["group"]] = dict(
            fire_id=item["fire_id"], original_flags=row["flags"],
            discovery_point=relation(area, row["lon"], row["lat"]),
            agency_point=relation(area, agency["longitude"], agency["latitude"]),
            mapped_acres=item["acres"], reported_acres=agency["fire_size"],
            camera_link=None, onset=None)
    check(len(results) == len({f["fire_id"] for f in results.values()}))
    return freeze(dest, dict(agency=FPA, mapping=MTBS, registry=REGISTRY, groups=results,
                             acceptance=False, field_evidence=False, training=False))


if __name__ == "__main__":
    print(run(*map(Path, sys.argv[1:])))
