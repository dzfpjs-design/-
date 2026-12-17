"""Official USFS MTBS perimeters, IRWIN events and named Sentinel-2 scene pairs."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from functools import lru_cache
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import threading
import time
import uuid

from scripts.fire_external_fetch import save, sha

QUERY = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MTBS_01/MapServer/63/query"
BASE = "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs"
INDEX = "2f6af60250d1b59b2816b3812f0b49eda2ee012c2f7b2896634fb74aad5b4c11"
FIELDS = "fire_id,fire_name,year,irwinid,fire_type,acres,map_id,map_prog,asmnt_type,ig_date,pre_id,post_id,perim_id,latitude,longitude"
PATTERN = r"[AB]\d{2}[A-Z]{3}\d{8}_30m"
lock = threading.Lock()
local = threading.local()


def scene(x):
    if not re.fullmatch(PATTERN, x):
        raise ValueError("Ambiguous scene key")
    sensor = x[0]
    tile = x[1:6]
    dt = x[6:14]
    name = f"S2{sensor}_{tile}_{dt}_0_L2A"
    return f"{BASE}/{int(tile[:2])}/{tile[2]}/{tile[3:]}/{dt[:4]}/{int(dt[4:6])}/{name}"


def eligible(rows):
    return [
        x
        for x in rows
        if x["pre_id"]
        and re.fullmatch(PATTERN, x["pre_id"])
        and re.fullmatch(PATTERN, x["post_id"] or "")
        and x["pre_id"][1:6] == x["post_id"][1:6]
        and "20220101" <= x["pre_id"][6:14] < str(x["ig_date"]) < x["post_id"][6:14]
    ]


class Unavailable(Exception):
    pass


def get(root, path, url, *, interval=None, params=None, limit=128000, cached=False):
    import requests
    import urllib3

    if path.exists():
        return path.read_bytes()
    if cached:
        raise FileNotFoundError(path)
    headers = {"Accept-Encoding": "identity"}
    if interval:
        start, length = interval
        if not 0 < length <= 1024 * 1024 or start < 0:
            raise ValueError("Bad TIFF span")
        headers["Range"] = f"bytes={start}-{start + length - 1}"
        limit = length
    if not hasattr(local, "session"):
        local.session = requests.Session()
    ledger = root / "ledger.json"
    for k in range(3):
        try:
            with local.session.get(url, params=params, headers=headers, stream=True, timeout=(8, 45)) as r:
                if r.status_code in (500, 502, 503, 504):
                    raise requests.ConnectionError()
                if r.status_code == 404:
                    raise Unavailable("Not in public archive")
                if interval:
                    if r.status_code != 206 or not r.headers.get("Content-Range", "").startswith(
                        f"bytes {start}-{start + length - 1}/"
                    ):
                        raise ValueError("Range not honored, HTTP " + str(r.status_code))
                elif r.status_code != 200:
                    raise ValueError("HTTP " + str(r.status_code))
                n = int(r.headers.get("Content-Length", limit))
                if n > limit or (interval and n != length):
                    raise ValueError("Unexpected length")
                with lock:
                    total = json.loads(ledger.read_bytes())["charged"] if ledger.exists() else 74000000
                    if total + n > 1950000000:
                        raise RuntimeError("Download ceiling")
                    save(ledger, dict(charged=total + n))
                raw = r.raw.read(n)
                if not raw or (len(raw) != n and (interval or "Content-Length" in r.headers)):
                    raise requests.ConnectionError()
                save(path, raw)
                return raw
        except (requests.RequestException, urllib3.exceptions.HTTPError, OSError):
            time.sleep(2**k)
    raise RuntimeError("Transfer interrupted; rerun same directory")


def inventory(root, cached=False):
    options = dict(
        f="json",
        where="year>=2023 AND fire_type='Wildfire' AND irwinid IS NOT NULL",
        outFields=FIELDS,
        returnGeometry="false",
        orderByFields="fire_id",
    )
    b = get(root, root / "incidents.json", QUERY, params=options, limit=2000000, cached=cached)
    if sha(b) != INDEX:
        raise ValueError("USFS metadata changed, use pinned snapshot")
    rows = [q["attributes"] for q in json.loads(b)["features"]]
    return rows, eligible(rows)


def head(root, x, band, cached=False):
    b = get(
        root,
        root / "pieces" / (x + "_" + band + ".hdr"),
        scene(x) + "/" + band + ".tif",
        interval=(0, 8192),
        cached=cached,
    )
    if not b.startswith(b"II*\x00"):
        raise ValueError("Not TIFF")
    return b


def prepare(root, workers):
    (root / "pieces").mkdir(exist_ok=True)
    _, fs = inventory(root)

    def task(x):
        try:
            head(root, x, "B12")
        except Unavailable:
            return x

    with ThreadPoolExecutor(max_workers=workers) as pool:
        items = list(pool.map(task, sorted({x["pre_id"] for x in fs})))
    print("Unavailable", len([v for v in items if v]))


GEOMETRY = "ff2e94289e848f755fa29133abcd333a56e11ba0590a6a05e95234acd9e63637"
BANDS = {"B8A": "nir08", "B12": "swir22", "SCL": "scl"}


def polygons(root, records, cached):
    ids = sorted(int(x["map_id"]) for x in records)
    result = {}
    digest = hashlib.sha256()
    for i in range(0, len(ids), 30):
        chunk = ids[i : i + 30]
        params = dict(
            f="geojson",
            where="map_id IN (" + ",".join(map(str, chunk)) + ")",
            outFields="map_id,fire_id,irwinid",
            outSR="4326",
            returnGeometry="true",
            orderByFields="map_id",
        )
        b = get(
            root, root / ("boundary-%03d.geojson" % i), QUERY, params=params, limit=25000000, cached=cached
        )
        digest.update((sha(b) + "\n").encode())
        for feature in json.loads(b)["features"]:
            pid = feature["properties"]["map_id"]
            if pid not in chunk or pid in result:
                raise ValueError("Ambiguous agency mapping")
            result[pid] = feature
    if set(result) != set(ids) or digest.hexdigest() != GEOMETRY:
        raise ValueError("Perimeter digest mismatch")
    return result


@lru_cache(None)
def transformer(epsg):
    from pyproj import Transformer

    return Transformer.from_crs(4326, epsg, always_xy=True)


def grid(page):
    geo = page.tags[34735].value
    keys = {geo[i]: geo[i + 1 : i + 4] for i in range(4, len(geo), 4)}
    tie = page.tags[33922].value
    if (
        keys[1025] != (0, 1, 1)
        or tie[:3] != (0, 0, 0)
        or page.tags[33550].value != (20, 20, 0)
        or page.shape != (5490, 5490)
        or page.tilewidth != 512
        or page.tilelength != 512
        or page.compression != 8
        or page.predictor != 2
    ):
        raise ValueError("Unrecognized 20 m COG")
    return keys[3072][2], tie[3], tie[4]


def separated(x, others):
    from pyproj import Geod

    geo = Geod(ellps="WGS84")
    for y in others:
        if (
            x["irwinid"] == y["irwinid"]
            or x["ig_date"] == y["ig_date"]
            or x["pre_id"][1:6] == y["pre_id"][1:6]
            or x["fire_name"].upper() == y["fire_name"].upper()
            or geo.inv(*x["center"], *y["center"])[2] < 25000
        ):
            return False
    return True


def plan(root):
    import tifffile
    import shapely
    from shapely.geometry import shape

    rows, records = inventory(root, True)
    geos = polygons(root, records, True)
    ids = Counter(x["irwinid"].upper() for x in rows)
    candidates = []
    for x in records:
        if (
            ids[x["irwinid"].upper()] != 1
            or not uuid.UUID(x["irwinid"]).int
            or x["map_prog"] != "MTBS"
            or x["fire_type"] != "Wildfire"
            or "COMPLEX" in x["fire_name"].upper()
        ):
            continue
        f = geos[x["map_id"]]
        if any(x[k] != f["properties"][k] for k in ("fire_id", "irwinid", "map_id")):
            raise ValueError("Incorrect agency identifiers")
        try:
            h = head(root, x["pre_id"], "B12", True)
        except FileNotFoundError:
            continue
        with tifffile.TiffFile(io.BytesIO(h)) as tif:
            epsg, ox, oy = grid(tif.pages[0])
        if epsg != 32600 + int(x["pre_id"][1:3]):
            raise ValueError("Wrong UTM zone")
        proj = transformer(epsg)
        g = shapely.transform(shape(f["geometry"]), proj.transform, interleaved=False)
        if not g.is_valid or abs(g.area / (x["acres"] * 4046.8564224) - 1) > 0.05:
            continue
        left, bottom, right, top = g.bounds
        if max(right - left, top - bottom) > 9000:
            continue
        x0 = round(((left + right) / 2 - ox) / 20) - 256
        y0 = round((oy - (top + bottom) / 2) / 20) - 256
        if min(x0, y0) < 0 or max(x0, y0) + 512 > 5490:
            continue
        center = proj.transform(ox + (x0 + 256) * 20, oy - (y0 + 256) * 20, direction="INVERSE")
        candidates.append(dict(**x, epsg=epsg, origin=[ox, oy], pixel=[x0, y0], center=list(center)))
    freq = Counter(x["pre_id"][1:6] for x in candidates)
    dates = Counter(x["ig_date"] for x in candidates)
    selected = []
    for x in sorted(candidates, key=lambda x: (freq[x["pre_id"][1:6]], dates[x["ig_date"]], x["fire_id"])):
        if separated(x, selected):
            selected.append(x)
    return selected


def stac(root, key, cached):
    src = scene(key)
    name = src.split("/")[-1]
    j = json.loads(get(root, root / "pieces" / (key + ".json"), src + "/" + name + ".json", cached=cached))
    p = j["properties"]
    if (
        j["id"] != name
        or p["platform"] != "sentinel-2" + key[0].lower()
        or p["datetime"][:10].replace("-", "") != key[6:14]
        or p["proj:epsg"] != 32600 + int(key[1:3])
    ):
        raise Unavailable("Metadata mismatch")
    return j


def tile_data(root, x, key, band, cached=False):
    import tifffile
    import numpy as np

    startx, starty = x["pixel"]
    result = np.empty((512, 512), dtype="<u2")
    with tifffile.TiffFile(io.BytesIO(head(root, key, band, cached))) as tif:
        p = tif.pages[0]
        if grid(p) != (x["epsg"], *x["origin"]) or p.dtype.name != ("uint8" if band == "SCL" else "uint16"):
            raise Unavailable("Misaligned layer")
        for yi in range(starty // 512, (starty + 511) // 512 + 1):
            for xi in range(startx // 512, (startx + 511) // 512 + 1):
                index = yi * 11 + xi
                path = root / "pieces" / f"{key}_{band}_{index}.tile"
                chunk = get(
                    root,
                    path,
                    scene(key) + "/" + band + ".tif",
                    interval=(p.dataoffsets[index], p.databytecounts[index]),
                    cached=cached,
                )
                a = p.decode(chunk, index)[0][0, :, :, 0]
                dx = xi * 512 - startx
                dy = yi * 512 - starty
                width, height = 512 - abs(dx), 512 - abs(dy)
                result[max(0, dy) : max(0, dy) + height, max(0, dx) : max(0, dx) + width] = a[
                    max(0, -dy) : max(0, -dy) + height, max(0, -dx) : max(0, -dx) + width
                ]
    return result


def download(root, records, workers):
    def task(pair):
        x, key = pair
        try:
            stac(root, key, False)
            for b in BANDS:
                tile_data(root, x, key, b)
        except Unavailable as exc:
            return (key, str(exc))

    failed = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pairs = [(x, key) for x in records for key in (x["pre_id"], x["post_id"])]
        for i, err in enumerate(pool.map(task, pairs), 1):
            if err:
                failed[err[0]] = err[1]
            save(root / "download.json", dict(processed=i, expected=len(pairs), failed=failed))
    return failed


PLAN = "93e49ba593140cbd4dd9ffae271928033ade5b9653b3eaaf166ac09ae8e63f69"


def corners(x):
    ox, oy = x["origin"]
    left = ox + 20 * x["pixel"][0]
    top = oy - 20 * x["pixel"][1]
    return left, top - 10240, left + 10240, top


def crossing(root, x, cached):
    """Official agency spatial query on the complete observation window, not a radius match."""
    params = dict(
        f="json",
        geometryType="esriGeometryEnvelope",
        geometry=",".join(map(str, corners(x))),
        inSR=x["epsg"],
        spatialRel="esriSpatialRelIntersects",
        where="ig_date>=" + x["pre_id"][6:14] + " AND ig_date<=" + x["post_id"][6:14],
        outFields="map_id,fire_id,irwinid,fire_type,ig_date",
        returnGeometry="false",
        orderByFields="map_id",
    )
    name = root / "checks" / (x["fire_id"] + ".json")
    j = json.loads(get(root, name, QUERY, params=params, cached=cached))
    if "features" not in j or j.get("exceededTransferLimit"):
        raise ValueError("Incomplete agency check")
    return [item["attributes"] for item in j["features"]]


def crosscheck(root, records, workers):
    (root / "checks").mkdir(exist_ok=True)
    with ThreadPoolExecutor(max_workers=min(3, workers)) as pool:
        for i, _ in enumerate(pool.map(lambda row: crossing(root, row, False), records), 1):
            save(root / "check-status.json", dict(processed=i, expected=len(records)))


def evidence(root, x, key):
    import numpy as np

    j = stac(root, key, True)
    product = j["properties"].get("s2:product_uri", "")
    if (
        not product.startswith("S2" + key[0] + "_MSIL2A_" + key[6:14])
        or "_T" + key[1:6] + "_" not in product
    ):
        raise Unavailable("Product identity mismatch")
    ox, oy = x["origin"]
    arrays = []
    for band, attr in BANDS.items():
        asset = j["assets"][attr]
        if asset["href"] != scene(key) + "/" + band + ".tif" or asset["proj:transform"] != [
            20,
            0,
            ox,
            0,
            -20,
            oy,
        ]:
            raise Unavailable("COG and STAC mismatch")
        info = asset["raster:bands"][0]
        if band != "SCL" and (info.get("scale") != 0.0001 or info.get("offset") != -0.1):
            raise Unavailable("Incompatible radiometry")
        arrays.append(tile_data(root, x, key, band, True))
    frame = np.stack(arrays, axis=-1)
    return frame, dict(
        key=key,
        product=product,
        utc=j["properties"]["datetime"],
        url=scene(key) + "/" + j["id"] + ".json",
        stac_sha256=sha((root / "pieces" / (key + ".json")).read_bytes()),
    )


def mask_window(x, feature):
    import shapely
    from shapely.geometry import shape
    from rasterio.features import rasterize
    from rasterio.transform import from_origin

    g = shapely.transform(shape(feature["geometry"]), transformer(x["epsg"]).transform, interleaved=False)
    left, bottom, right, top = corners(x)
    if not g.within(shapely.box(left, bottom, right, top)):
        raise ValueError("Truncated perimeter")
    # 0 outside, 1 within, 2 exterior buffer excluded from background.
    return rasterize(
        [(g.buffer(240), 2), (g, 1)],
        out_shape=(512, 512),
        transform=from_origin(left, top, 20, 20),
        fill=0,
        dtype="uint8",
    )


def terrain(frame):
    import numpy as np

    return (frame[..., :2] > 0).all(axis=-1) & np.isin(frame[..., 2], (4, 5))


def quality(mask, before, after):
    valid = terrain(before) & terrain(after)
    inside = int((mask == 1).sum())
    exterior = int(((mask == 0) & valid).sum())
    both = int(((mask == 1) & valid).sum())
    ok = inside > 0 and both * 2 >= inside and exterior >= 2500
    return dict(target=inside, clear_target=both, clear_far_background=exterior, coverage_ok=ok)


def check_arrays(root, folder, token, arr):
    import numpy as np

    name = folder + "/" + token + ".npy"
    stream = io.BytesIO()
    np.save(stream, arr, allow_pickle=False)
    raw = stream.getvalue()
    digest = sha(raw)
    path = root / name
    if path.exists():
        if sha(path.read_bytes()) != digest:
            raise ValueError("Corrupt derivative: " + name)
    else:
        save(path, raw)
    return dict(file=name, sha256=digest, shape=list(arr.shape))


def release(root, records, failures):
    import numpy as np

    for folder in ("data", "perimeters"):
        (root / folder).mkdir(exist_ok=True)
    polygons_by_id = polygons(root, inventory(root, True)[1], True)
    rows = []
    labels = []
    rejected = {}
    seen = set()
    for i, x in enumerate(records):
        identity = x["fire_id"]
        if x["pre_id"] in failures or x["post_id"] in failures:
            rejected[identity] = "unavailable_scene"
            continue
        try:
            before, st1 = evidence(root, x, x["pre_id"])
            after, st2 = evidence(root, x, x["post_id"])
        except Unavailable as exc:
            rejected[identity] = str(exc)
            continue
        feature = polygons_by_id[x["map_id"]]
        mask = mask_window(x, feature)
        check = quality(mask, before, after)
        intersections = crossing(root, x, True)
        unique = bool(
            len(intersections) == 1
            and all(
                intersections[0][k] == x[k]
                for k in ("map_id", "fire_id", "irwinid", "ig_date", "fire_type")
            )
        )
        frame_sums = [sha(a.tobytes()) for a in (before, after)]
        if frame_sums[0] == frame_sums[1] or any(d in seen for d in frame_sums):
            rejected[identity] = "identical_pixels"
            continue
        seen.update(frame_sums)
        token = sha((identity + ":" + x["irwinid"]).encode())
        pair = check_arrays(root, "data", token, np.stack([before, after]))
        label = check_arrays(root, "perimeters", token, mask)
        rows.append(dict(key=token, epsg=x["epsg"], bounds=corners(x), frames=[st1, st2], **pair))
        labels.append(
            dict(
                key=token,
                record=x,
                intersections=intersections,
                unique=unique,
                **check,
                usable=unique and check["coverage_ok"],
                source_sha256=sha(json.dumps(feature, sort_keys=True).encode()),
                **label,
            )
        )
    publish(root / "inputs.json", rows, INPUTS_SHA)
    publish(root / "labels.json", labels, LABELS_SHA)
    summary = dict(
        planned=len(records),
        decoded=len(rows),
        rejected=rejected,
        non_unique=sum(not m["unique"] for m in labels),
        insufficient_coverage=sum(not m["coverage_ok"] for m in labels),
        usable=sum(m["usable"] for m in labels),
        states=len(set(m["record"]["fire_id"][:2] for m in labels if m["usable"])),
        years=dict(Counter(str(m["record"]["year"]) for m in labels if m["usable"])),
        inputs_sha256=sha((root / "inputs.json").read_bytes()),
        labels_sha256=sha((root / "labels.json").read_bytes()),
    )
    publish(root / "summary.json", summary, SUMMARY_SHA)
    return summary


INPUTS_SHA = "23f6bfb185326ec8e9c79cd728e33c86b72bd8fb76bd22cf515be8dee6049224"
LABELS_SHA = "1ced117d788988ccb80615f7409295b1cc27ad853eb0b64c7d11fb5ee29d7082"
SUMMARY_SHA = "c3833a46b7f6d97b887ed5c627838efd2fb2b1500df9ce89fc46c8b52b6277b5"


def publish(path, records, expected):
    raw = json.dumps(records, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    if sha(raw) != expected:
        raise ValueError("Not the pinned cohort: " + path.name)
    if path.exists():
        if sha(path.read_bytes()) != expected:
            raise ValueError("Corrupted manifest: " + path.name)
    else:
        save(path, raw)


def verify_gdal(root, records):
    """Cross-check three fixed observations using an independent GeoTIFF reader."""
    import numpy as np
    import tifffile
    from rasterio.io import MemoryFile
    from rasterio.windows import Window

    matched = 0
    for x in (records[i] for i in (0, 52, 123)):
        for key in (x["pre_id"], x["post_id"]):
            for band in BANDS:
                hdr = head(root, key, band, True)
                with tifffile.TiffFile(io.BytesIO(hdr)) as tif, MemoryFile() as m:
                    p = tif.pages[0]
                    last = max(i + j for i, j in zip(p.dataoffsets, p.databytecounts))
                    if not 0 < last < 100000000:
                        raise ValueError("Unexpected TIFF layout")
                    m.write(hdr)
                    m.seek(last)
                    m.write(b"\x00")
                    for path in (root / "pieces").glob(key + "_" + band + "_*.tile"):
                        index = int(path.stem.split("_")[-1])
                        m.seek(p.dataoffsets[index])
                        m.write(path.read_bytes())
                    m.seek(0)
                    with m.open() as src:
                        actual = src.read([1], window=Window(*x["pixel"], 512, 512))[0]
                        if src.crs.to_epsg() != x["epsg"] or not np.array_equal(
                            actual, tile_data(root, x, key, band, True)
                        ):
                            raise ValueError("GDAL pixel verification failed")
                        matched += 1
    return matched


def audit(root):
    """Count source scene classifications outside the buffer without assigning fire truth."""
    import numpy as np

    labels = {m["key"]: m for m in json.loads((root / "labels.json").read_bytes()) if m["usable"]}
    n = np.zeros(12, dtype=np.int64)
    covered = Counter()
    for row in json.loads((root / "inputs.json").read_bytes()):
        if row["key"] not in labels:
            continue
        label = labels[row["key"]]
        mask = np.load(root / label["file"], allow_pickle=False)
        frames = np.load(root / row["file"], allow_pickle=False)
        codes = frames[..., 2][:, mask == 0]
        n += np.bincount(codes.ravel(), minlength=12)
        for kind, values in {
            "water": [6],
            "cloud": [8, 9, 10],
            "cloud_shadow": [3],
            "snow_ice": [11],
        }.items():
            covered[kind] += int(np.isin(codes, values).any())
    save(
        root / "background.json",
        dict(
            incidents_with_code=dict(covered),
            exterior_scl_counts=n.tolist(),
            clear_target=sum(m["clear_target"] for m in labels.values()),
            clear_exterior=sum(m["clear_far_background"] for m in labels.values()),
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--workers", choices=range(1, 8), type=int, default=4)
    parser.add_argument(
        "--fetch", action="store_true", help="Allow public source downloads; offline by default"
    )
    opts = parser.parse_args()
    root = opts.root
    if opts.fetch:
        root.mkdir(parents=True, exist_ok=True)
        prepare(root, opts.workers)
        polygons(root, inventory(root, True)[1], False)
    records = plan(root)
    publish(root / "plan.json", records, PLAN)
    if opts.fetch:
        failures = download(root, records, opts.workers)
        crosscheck(root, records, opts.workers)
    else:
        report = json.loads((root / "download.json").read_bytes())
        if report["processed"] != report["expected"] or report["expected"] != len(records) * 2:
            raise ValueError("Not all observations checked")
        failures = report["failed"]
    summary = release(root, records, failures)
    audit(root)
    print(
        json.dumps(
            dict(
                usable=summary["usable"],
                verified_bands=verify_gdal(root, records),
                labels=LABELS_SHA,
                inputs=INPUTS_SHA,
            )
        )
    )


if __name__ == "__main__":
    main()
