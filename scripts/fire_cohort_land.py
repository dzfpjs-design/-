"""Offline cover around both reported locations, independent of camera pixels."""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
from pathlib import Path
from urllib.parse import urlencode

from scripts import fire_incident_units as units
from scripts.fire_archive_groups import bearing
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_incident_source import SERVICE
from scripts.fire_occurrence_source import verified_json

TILES = {
    "N33W120": "61e0909a51e2e76a6f153599316753370be937d0ce150261d023006a80613385",
    "N33W117": "e0da12cba97b3bf9480fd7d88efb4e4518aed6448e4a5d8a83a40d4fbe12545b",
    "N30W117": "97c3059ad1ed1937e1cc0a4978e907ccf4e1f9e7ad6d58a70279e15b16969e0a",
    "N36W123": "cd255268fb81c7073bf10e5325e1d11c601dde5dc5ccd9c1f0b40a8bcb8a9b29",
    "N30W120": "3242f339a2a0c06d2d7a5612f4702d01d24333273571cb12f7d09faa9228f916",
    "N33W123": "1c8fc597b2e6299b7d90425d2092590ce0dcd15d6c354f42ecf13fbc398df121",
}
PAGES = (
    (0, 500, "094aaea96d19f526289800d3f802e054486856cc0db24ec08603a22c7ce60a4c"),
    (500, 500, "086820d18f3ff982db60909579f5fff82accd1e211c4de2986a8ccd2e133ccc9"),
    (1000, 500, "ab3c45b8e4a368219a9a5f28bddf6b0ab39f8998cbbc3a9ed3b5384e41aeb44f"),
    (1500, 233, "b6df1fd6cf71e7901d2db56fcf3115c5258d704dbb12d87e07e3d80de9cf423b"),
)
FIELDS = ("OBJECTID,IrwinID,UniqueFireIdentifier,InitialLatitude,InitialLongitude,IncidentTypeCategory,"
          "FireDiscoveryDateTime,FireOutDateTime,IsValid,IsQuarantined,CpxID,IsCpxChild,POOState,"
          "IncidentSize,DiscoveryAcres,FinalAcres,InitialResponseAcres,PredominantFuelGroup,"
          "PredominantFuelModel,FireBehaviorGeneral")
WHERE = ("POOState='US-CA' AND IncidentTypeCategory='WF' AND FireDiscoveryDateTime >= DATE '2026-09-19'"
         " AND FireDiscoveryDateTime < DATE '2026-12-21'")
RADII = (100, 250, 500)
LAND_PIN = "4df5f24ce36841c591b954f6803693e358b49e10c34eebbce63b07fb98518cb6"
BOUNDARY_LAND_PIN = "a6d46747d97ba2cdcce55ac9e6a305bc29d9904cfdcfa60d6164e084ce316884"
CALIFORNIA_PIN = "30e6bdb6c4d29557e5c93d721491125432e1da150205b0640b1898a3d04d9931"


def updates(directory):
    result, last = {}, -1
    for offset, count, pin in PAGES:
        url = SERVICE + "?" + urlencode(dict(f="json", where=WHERE, outFields=FIELDS,
            resultOffset=offset, resultRecordCount=500, orderByFields="OBJECTID",
            returnGeometry="true", outSR=4326))
        batch = verified_json(directory/(hashlib.sha256(url.encode()).hexdigest()+".json"), pin)
        check(batch["spatialReference"]["wkid"] == 4326 and len(batch["features"]) == count
              and bool(batch.get("exceededTransferLimit")) == (count == 500))
        for it in batch["features"]:
            row = it["attributes"]
            key = units.canonical(row["IrwinID"])
            check(row["OBJECTID"] > last and key not in result and row["POOState"] == "US-CA"
                  and row["IncidentTypeCategory"] == "WF", "Unexpected registry revision")
            result[key] = it
            last = row["OBJECTID"]
    return result


def tiles(directory, stack):
    import rasterio
    result = {}
    for key, pin in TILES.items():
        path = directory / ("ESA_WorldCover_10m_2021_v200_" + key + "_Map.tif")
        with path.open("rb") as f:
            check(hashlib.file_digest(f, "sha256").hexdigest() == pin, "Changed land cover")
        data = stack.enter_context(rasterio.open(path))
        south, west = int(key[1:3]), -int(key[4:])
        check(data.crs.to_epsg() == 4326 and data.shape == (36000,36000)
              and data.nodata == 0 and data.dtypes == ("uint8",)
              and data.transform.almost_equals(rasterio.Affine(1/12000, 0, west, 0, -1/12000, south+3)))
        result[west, south] = data
    return result


def profile(layers, geod, lon, lat):
    import numpy as np
    from rasterio.windows import Window

    # Global integer pixel grid, including neighbours across the tile edge.
    check(-126 < lon < -113 and 30 < lat < 43)
    xx = np.arange(-88,89) + int(np.floor(lon*12000))
    yy = np.arange(-88,89) + int(np.floor(lat*12000))
    x, y = np.meshgrid((xx+.5)/12000, (yy+.5)/12000)
    _, _, metres = geod.inv(np.full_like(x,lon), np.full_like(y,lat), x,y)
    check(not any(side.min() <= max(RADII) for side in (metres[0],metres[-1],metres[:,0],metres[:,-1])))
    data = np.zeros(metres.shape, dtype=np.uint8)
    for i in np.unique(xx//36000):
        for j in np.unique(yy//36000):
            cols, rows = xx//36000 == i, yy//36000 == j
            crop = np.ix_(rows,cols)
            if metres[crop].min() > max(RADII):
                continue
            source = layers[int(i)*3,int(j)*3]
            window = Window(int(xx[cols][0]%36000),35999-int(yy[rows][-1]%36000),
                            int(cols.sum()),int(rows.sum()))
            data[crop] = source.read(1,window=window)[::-1]
    return {str(radius): dict(sorted(Counter(str(int(x)) for x in data[metres<=radius]).items()))
            for radius in RADII}


def majority(hist):
    total = sum(hist.values())
    check(total > 0)
    trees = hist.get("10",0)
    if 2*trees >= total:
        return "tree"
    if 2*(trees+hist.get("0",0)) < total:
        return "other"
    return "unknown"


def dominant(hist):
    """WorldCover class with the most pixels, only when missing data cannot change it."""
    check(all(type(n) is int and n >= 0 for n in hist.values()))
    ranked = sorted((n,k) for k,n in hist.items() if k != "0")
    next_count = ranked[-2][0] if len(ranked) > 1 else 0
    if not ranked or ranked[-1][0] <= next_count + hist.get("0",0):
        return "unknown"
    return ranked[-1][1]


def groups(clip):
    if clip.get("ambiguous") is True:
        return dict.fromkeys(("initial","mapped","both"), "ambiguous")
    first, second = (dominant(clip[k]["250"]) for k in ("initial","mapped"))
    common = "unknown" if "unknown" in (first,second) else first if first == second else "different"
    return dict(initial=first, mapped=second, both=common)


def strata(data, *, review=None, scored=None):
    """Diagnostic per-view counts only. Never select or exclude a clip based on a score."""
    from scripts.fire_blind_infer import digest

    check((review is None) == (scored is None))
    bins = {k:{} for k in ("initial", "mapped", "both")}
    for src, clip in data["clips"].items():
        for name, group in groups(clip).items():
            bins[name].setdefault(group, []).append(src)
    counts = {name:{k:len(v) for k,v in group.items()} for name,group in bins.items()}
    report = dict(cover_year=data["cover_year"], radius=250, views=counts,
                  acceptance=False, field_evidence=False, independent_fires=None)
    if review is None:
        return report
    report.update(comparison=digest(scored), by_cover=score_bins(bins["both"],review,scored))
    return report


def score_bins(bins, review, scored):
    """Every reviewed sequence must be counted exactly once, including unresolved ones."""
    from scripts.fire_blind_compare import aggregate
    labels = {c["source_sha256"]:c for c in review["cases"]}
    sources = [s for entries in bins.values() for s in entries]
    check(len(labels) == len(review["cases"]) == len(sources) and labels.keys() == set(sources))
    check(scored["mode"] == "reviewed" and scored["acceptance"] is False
          and scored["details"].keys() == {c["id"] for c in labels.values()
                                          if c["answer"]["verdict"]=="smoke"})
    report = {}
    for group, sources in bins.items():
        cases = [labels[s] for s in sources]
        visible = [scored["details"][c["id"]] for c in cases if c["answer"]["verdict"]=="smoke"]
        report[group] = dict(
            status=dict(Counter(c["answer"]["verdict"] for c in cases)),
            unresolved=sum(item["unresolved"]>0 for item in visible),
            all=aggregate([v["all"] for v in visible]),
            common=aggregate([v["common"] for v in visible]))
    return report


def location_conflict(event, record):
    a = record["attributes"]
    check(units.canonical(event["irwin"]) == units.canonical(a["IrwinID"]))
    return bool(a["UniqueFireIdentifier"] != event["official_id"] or
            a["FireDiscoveryDateTime"]//1000 != event["reported"] or
            (a["InitialLatitude"],a["InitialLongitude"]) != (event["lat"],event["lon"]) or
            a["IsValid"] != 1 or a["IsQuarantined"] or a["CpxID"] or a["IsCpxChild"])


def corroboration(geod, event, names, california):
    """Preserve discrepancies even with an exact name and discovery-time match."""
    from datetime import datetime
    name = names.get(event["irwin"], "")
    def clean(text):
        return (text or "").strip().upper().removesuffix(" FIRE")
    links = []
    for item in california:
        delta = datetime.fromisoformat(item["Started"].replace("Z","+00:00")).timestamp()-event["reported"]
        if abs(delta) > 900 or item["Longitude"] is None or item["Latitude"] is None:
            continue
        metres = geod.inv(event["lon"],event["lat"],item["Longitude"],item["Latitude"])[2]
        if metres <= 2000:
            links.append(dict(id=item["UniqueId"], same_name=bool(clean(name)) and
                              clean(name)==clean(item["Name"]), delta_seconds=delta,
                              metres=round(metres,3)))
    return dict(has_name=bool(clean(name)), candidates=links)


def screen(root, directory, *, boundary=False):
    from pyproj import Geod
    geod = Geod(ellps="WGS84")
    fresh = updates(directory/"发现与结案")
    if boundary:
        from scripts.fire_archive_groups import registry
        from scripts.fire_boundary_archive import PLAN
        from scripts.fire_boundary_review import FOLDER, INVENTORY
        california = verified_json(root/"跨机构火情核对-1219/ca-2026.json",CALIFORNIA_PIN)
        names = {units.canonical(k):v.get("IncidentName") for k,v in
                 registry(root/"新火情留出-1221",root/"新火情补充-1222").items()}
        selection = verified_json(root/FOLDER/"inventory.json", INVENTORY)
        cues = {w["uid"]:w for w in selection["windows"]}
        old = []
        for cue in verified_json(root/FOLDER/"plan.json", PLAN)["rows"]:
            if cue["uid"] not in cues:
                continue
            v = cue["view"]
            old.append(dict(irwin=cue["uid"], official_id=cue["number"], reported=cue["reported"],
                            **cue["point"], station_lat=v["lat"], station_lon=v["lon"],
                            center_deg=v["azimuth"], hfov=v["hfov"], sha256=cue["uid"]))
    else:
        old = verified_json(root/"林区远景细节-1222/同视场分组/holdout.json",units.HOLDOUT)["events"]
    records = {}
    with ExitStack() as stack:
        layers = tiles(directory/"地表覆盖",stack)
        for event in old:
            entry = fresh[units.canonical(event["irwin"])]
            check(not location_conflict(event,entry), "Preserve and review conflicting registry")
            a, b = entry["attributes"], entry["geometry"]
            point = (a["InitialLongitude"],a["InitialLatitude"])
            mapped = (b["x"],b["y"])
            gap = geod.inv(*point,*mapped)[2]
            one, two = (profile(layers,geod,*position) for position in (point,mapped))
            new = bearing(dict(lat=event["station_lat"],lon=event["station_lon"]),
                          dict(lat=b["y"],lon=b["x"]))
            deviation = abs((new-event["center_deg"]+180)%360-180)
            records[event["sha256"]] = dict(initial=one, mapped=two,
                metres=round(gap,3), outside=deviation > event["hfov"]/2,
                discovery_acres=a["DiscoveryAcres"], final_acres=a["FinalAcres"],
                fuel_group=a["PredominantFuelGroup"], fuel_model=a["PredominantFuelModel"])
            if boundary:
                records[event["sha256"]]["state"] = corroboration(geod,event,names,california)
    check(len(records) == len(old) == (64 if boundary else 113))
    rows = list(records.values())
    by_scale = {}
    for key in map(str,RADII):
        count = Counter()
        for r in rows:
            a,b = (majority(r[k][key]) for k in ("initial","mapped"))
            count["unknown" if "unknown" in (a,b) else a if a == b else "disagree"] += 1
        by_scale[key] = dict(count)
    result = dict(scale=by_scale, registered=len(rows), map_outside=sum(r["outside"] for r in rows),
                offset_gt250=sum(r["metres"] > 250 for r in rows),
                offset_gt1000=sum(r["metres"] > 1000 for r in rows),
                no_final_size=sum(r["final_acres"] is None for r in rows),
                no_fuel=sum(not (r["fuel_model"] or r["fuel_group"]) for r in rows),
                clips=records, cover_year=2021, confirmed_forest_fires=None,
                field_evidence=False, acceptance=False, training=False)
    if boundary:
        from scripts.fire_boundary_review import BINDING, windows
        from scripts.fire_blind_infer import digest
        result.update(registered_points=records, clips={}, archive=BINDING)
        for item, clip in windows(root, verify_bytes=False):
            result["clips"][clip.digest] = classify_window(item["ids"], cues, records)
        check(digest([INVENTORY,list(result["clips"])]) == BINDING)
    return result


def classify_window(ids, cues, records):
    """One diagnostic stratum per unique window, never credit a competing ignition."""
    if len(ids) == 1:
        key, = ids
        context = cues[key]["context"]
        entry = records[key]
        matches = entry["state"]["candidates"]
        disputed = len(matches) > 1 or any(not x["same_name"] or x["metres"] > 250 for x in matches)
        if not (context["other"] or context["unplaced"] or entry["outside"]
                or entry["metres"] > 250 or disputed):
            return entry
    return dict(ambiguous=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--boundary", type=Path, help="Separate output for the cross-file archive")
    args = parser.parse_args()
    private_folder(args.directory)
    output = args.boundary or args.directory
    private_folder(output)
    check(not args.boundary or output.resolve() != args.directory.resolve())
    data = screen(args.root, args.directory, boundary=bool(args.boundary))
    print("Map audit", freeze(output/"位置与植被.json",data))
    print("Groups", freeze(output/"环境分组.json",strata(data)))
    print({k:v for k,v in data.items() if k not in ("clips","registered_points")})
