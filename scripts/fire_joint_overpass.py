"""Time-ordered case review. Registration points, camera times and product times
are intentionally separate. No online grant, device, event write or learned rule.
"""
import argparse
import csv
from datetime import datetime
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path

from scripts import fire_incident_units as units
from scripts.fire_joint_archive import (
    ASOS_PIN, CAMERAS, GOES_PIN, UTC, product_times, read, replay, require, verify,
)

# Use only the primary published location. Never select coordinates by looking
# at the satellite output. These are NOT surveyed smoke/plume locations.
EVENTS = {
    "2025-CALFD-000738": ("Palisades", "SMO", "007"),
    "2025-CALAC-009087": ("Eaton", "BUR", "008"),
}
STATIONS = {"SMO": (-118.4471, 34.0210), "BUR": (-118.3587, 34.2007)}
ARMS = ("smokeynet", "yolo11n", "temporal")


def registered(root, cameras):
    ledger = units.locked(root / "独立火情溯源/事件与画面.json", units.ORIGIN)
    rows = units.development_registry(root)
    selected = [e for e in ledger["events"] if e["dispatch"] in EVENTS]
    ids = units.identities(rows, [e["irwin"] for e in selected])
    require(len(ids) == len(selected) == len(EVENTS), "Non-unique fire registry")
    used = set()
    for event in selected:
        name, station, day = EVENTS[event["dispatch"]]
        require(ids[units.canonical(event["irwin"])] == event["dispatch"]
                and name == event["name"] and event["points"]["mapped"]["inside"],
                "Wrong event or unverified map point")
        row, = (r for r in rows if r["UniqueFireIdentifier"] == event["dispatch"])
        discovery = datetime.fromisoformat(event["discovery"])
        require(discovery.timestamp() == row["FireDiscoveryDateTime"] / 1000
                and discovery.astimezone(UTC).strftime("%j") == day, "Registry clock drift")
        for view in event["views"]:
            group = view["group"]
            require(group not in used and group in cameras
                    and CAMERAS[group][0] == view["onset"], "Unbound camera")
            used.add(group)
            sequence = cameras[group]
            hashes = dict(zip(sequence.epochs, sequence.hashes, strict=True))
            require(all(hashes.get(f["stamp"]) == f["sha256"] for f in view["frames"]),
                    "Camera anchor changed")
        yield dict(name=name, code=event["dispatch"], station=station, day=day,
                   registered=discovery.timestamp(), views=event["views"],
                   point=(row["mapLongitude"], row["mapLatitude"]))
    require(used == set(cameras), "Unexpected archive")


def classify(mask, dqf):
    # Conservative display, never reclassify a low/obscured pixel as clear.
    if dqf == 0 and mask in (10, 11, 13, 30, 31, 33):
        return "heat"
    if dqf == 0 and mask in (12, 14, 15, 32, 34, 35):
        return "uncertain"
    if dqf == 1 and mask == 100:
        return "quiet"
    return "gap"


def index_for(axis, target):
    import numpy as np
    delta = float(axis.attrs["scale_factor"].item())
    origin = float(axis.attrs["add_offset"].item())
    require(axis.attrs["units"] == b"rad" and delta != 0 and
            np.array_equal(axis[...], np.arange(len(axis))), "Unexpected ABI axis")
    coordinate = (target - origin) / delta
    nearest = math.floor(coordinate + .5)
    require(1 <= nearest < len(axis) - 1 and abs(coordinate - nearest) < .5,
            "Point outside raster or ambiguous")
    return nearest, origin + nearest * delta


def sample(path, point):
    import h5py
    from pyproj import Proj
    clocks = product_times(path.name)
    with h5py.File(path, "r") as ds:
        require(ds.attrs["platform_ID"] == b"G18" and ds.attrs["scene_id"] == b"CONUS"
                and ds.attrs["dataset_name"].decode() == path.name, "Incorrect ABI granule")
        keys = ("time_coverage_start", "time_coverage_end", "date_created")
        require(tuple(datetime.fromisoformat(ds.attrs[k].decode()) for k in keys) == clocks,
                "Product and file times disagree")
        proj = ds["goes_imager_projection"].attrs
        require(proj["grid_mapping_name"] == b"geostationary" and proj["sweep_angle_axis"] == b"x"
                and proj["latitude_of_projection_origin"].item() == 0, "Unexpected grid")
        h = proj["perspective_point_height"].item()
        geos = Proj(proj="geos", h=h, a=proj["semi_major_axis"].item(),
                    b=proj["semi_minor_axis"].item(), sweep="x",
                    lon_0=proj["longitude_of_projection_origin"].item())
        x, y = geos(*point, errcheck=True)
        col, cx = index_for(ds["x"], x/h)
        row, cy = index_for(ds["y"], y/h)
        center = geos(cx*h, cy*h, inverse=True, errcheck=True)
        shape = len(ds["y"]), len(ds["x"])
        require(all(ds[k].shape == shape for k in ("DQF", "Mask", "Power"))
                and ds["Power"].attrs["units"] == b"MW", "Invalid grid")
        cells = []
        for i in range(row-1, row+2):
            for j in range(col-1, col+2):
                flag, quality = int(ds["Mask"][i,j]), int(ds["DQF"][i,j])
                cells.append(dict(flag=flag, quality=quality, kind=classify(flag, quality)))
        power = float(ds["Power"][row,col])
        start, end, available = [x.timestamp() for x in clocks]
        return dict(start=start, end=end, at=available, row=row, col=col,
                    center=center, cells=cells, kind=cells[4]["kind"],
                    mw=round(power, 2) if cells[4]["kind"] == "heat" and 0 <= power <= 200000 else None)


def weather(archive, station, point):
    from pyproj import Geod
    lon, lat = STATIONS[station]
    distance = Geod(ellps="WGS84").inv(*point, lon, lat)[2] / 1000
    data = csv.DictReader(io.StringIO(read(archive / "asos.csv", pin=ASOS_PIN).decode("ascii")))
    rows = []
    for line in data:
        if line["station"] != station:
            continue
        require((float(line["lon"]), float(line["lat"])) == (lon, lat), "Station moved")
        at = datetime.strptime(line["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp()
        def reading(key, scale, top):
            val = line[key]
            if val == "M":
                return None
            n = float(val) * scale
            require(0 <= n <= top, "Invalid weather measurement")
            return round(n, 2)
        rows.append(dict(at=at, wind=reading("sknt", 1852/3600, 150),
                         gust=reading("gust", 1852/3600, 150), humidity=reading("relh", 1, 100)))
    return round(distance, 1), rows


def latest(rows, stamp, age):
    # Never take a later scan or borrow a missing field from another report.
    candidates = [r for r in rows if 0 <= stamp - r["at"] <= age]
    if not candidates:
        return None
    when = max(r["at"] for r in candidates)
    ties = [r for r in candidates if r["at"] == when]
    return ties[0] if all(r == ties[0] for r in ties) else None


def review_clock(scans, weather_rows, moment):
    scan = latest(scans, moment, 600)
    if scan and (scan["end"] > scan["at"] or moment - scan["start"] > 900):
        scan = None
    return dict(satellite=scan, weather=latest(weather_rows, moment, 900))


def predictions(folder, seq, group, binding, pin):
    data = json.loads(read(folder / (group + ".json"), pin=pin))
    require(data["binding"] == binding and data["view"] == seq.key, "Checkpoint identity")
    result = []
    history = []
    for t, f, pin, row in zip(seq.epochs, seq.files, seq.hashes, data["rows"], strict=True):
        require((row["epoch"], row["sha256"]) == (t, pin), "Frame association changed")
        a, b, c = (row[k] for k in ARMS)
        require(0 <= b["score"] <= 1 and b["response"] is (b["score"] >= .5)
                and c["alarm"] is b["response"] and type(c["response"]) is bool
                and (c["response"] or not c["alarm"]), "Invalid main response")
        if a:
            require(0 <= a["score"] <= 1 and a["response"] is (a["score"] > .9)
                    and 48 <= a["gap"] <= 72 and (t-a["gap"], a["previous"]) in history,
                    "Wrong specialist predecessor")
        history.append((t,pin))
        result.append(dict(at=t, file=f"archive/{group}/{f}",
                           smokeynet=a, yolo11n=b, temporal=c))
    return result


def first(rows, key, *, paired=False):
    return next((r["at"] for r in rows if (not paired or r["smokeynet"])
                 and r[key] and r[key]["response"]), None)


def assemble(event, folder, names, cameras, binding, outputs):
    archive = folder / "archive"
    scans = [sample(archive / "goes" / n, event["point"]) for n in names
             if product_times(n)[0].strftime("%j") == event["day"]]
    require(len(scans) == 36 and len({(v["col"],v["row"]) for v in scans}) == 1
            and all(0 < b["at"]-a["at"] < 600 for a,b in zip(scans, scans[1:])), "Scan continuity")
    distance, meteo = weather(archive, event["station"], event["point"])
    hot = next((s for s in scans if s["kind"] == "heat"), None)
    camera_rows = []
    for view in event["views"]:
        group = view["group"]
        frames = predictions(folder, cameras[group], group, binding, outputs[group])
        camera_rows.append(dict(title=view["title"], onset=view["onset"], group=group,
                                in_view=view["station"]["within"], frames=frames,
                                responses={key: first(frames, key) for key in ARMS},
                                paired={key: first(frames, key, paired=True) for key in ARMS}))
    frames = [f for v in camera_rows for f in v["frames"]]
    points = sorted({f["at"] for f in frames} | {event["registered"]} | {s["at"] for s in scans})
    steps = []
    for t in points:
        views = [latest(v["frames"], t, 90) for v in camera_rows]
        positions = [v["frames"].index(frame) if frame else None
                     for v, frame in zip(camera_rows,views,strict=True)]
        steps.append(dict(at=t, views=positions, **review_clock(scans, meteo, t)))
    return dict(name=event["name"], code=event["code"], point=event["point"],
                station=event["station"], distance=distance, registered=event["registered"],
                first_heat=hot, cameras=camera_rows, steps=steps)


def run(root, folder):
    names, cameras = verify(folder / "archive")
    plan = read(folder / "input.json")
    doc = json.loads(plan)
    require(doc["views"] == {g:seq.identity() for g,seq in cameras.items()} and
            doc["recipe"]["weights"] == units.WEIGHTS and doc["recipe"]["thresholds"] == [.9, .5]
            and doc["recipe"]["arms"] == list(ARMS) and doc["blind"] is False
            and doc["field_evidence"] is False, "Not this development replay")
    binding = sha256(plan).hexdigest()
    receipts = json.loads(read(folder / "scores.json"))
    require(receipts["binding"] == binding and set(receipts["outputs"]) == set(cameras)
            and all(isinstance(v, str) and len(v) == 64 for v in receipts["outputs"].values()),
            "Wrong set of model results")
    cases = [assemble(e, folder, names, cameras, binding, receipts["outputs"])
             for e in registered(root, cameras)]
    return dict(cases=cases, development=True, blind_events=0, field_evidence=False,
                inputs=dict(binding=binding, goes=GOES_PIN, weather=ASOS_PIN, origin=units.ORIGIN,
                            registry=units.REGISTRY, predictions=receipts["outputs"]))


def render(report, folder):
    from tempfile import NamedTemporaryFile
    template = Path(__file__).with_name("fire_joint_review.html").read_text(encoding="utf-8")
    data = json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    page = template.replace("__REVIEW_DATA__", data.replace("<", "\\u003c"))
    with NamedTemporaryFile(dir=folder, delete=False) as target:
        target.write(page.encode())
    os.replace(target.name, folder / "火场观测回看.html")


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    report = run(args.root, args.folder)
    print(replay.freeze(args.folder / "review.json", report))
    render(report, args.folder)
