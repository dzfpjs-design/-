"""Offline satellite event inventory. An event ID never links a separate camera report."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import argparse
import csv
from datetime import date
import io
import json
from pathlib import Path
import struct
import threading
import time
import zipfile
import zlib

from scripts.fire_external_fetch import save, sha

REPO = (
    "https://raw.githubusercontent.com/zhaoyutim/TS-SatFire/da7573219967edfe17e317310b66fd8a913f4a2e/roi/"
)
URL = "https://www.kaggle.com/api/v1/datasets/download/z789456sx/ts-satfire?datasetVersionNumber=12"
SIZE = 74239172159
START = 74237731443
PINS = {
    "ts-central.bin": "156e0a75b4a01c111a18f5446c7a9bae9944af7665dc12985c0c8ab8bb2eb2a5",
    "ts-fire_all.csv": "471253b78307f430c78ab24d456a9c299c02a96cee57e2e55312c7857f427b83",
    "ts-fire_all_test.csv": "e53641703c2e82778982209081efe1e43db9ae230646ce95d238d7bda236aad1",
}


class Tail(io.BytesIO):
    def tell(self):
        return super().tell() + START

    def seek(self, offset, whence=0):
        return super().seek(offset - START if whence == 0 else offset, whence) + START


def get(low, high, charge=None):
    import requests
    import urllib3

    if not 0 <= low < high <= SIZE or high - low > 10_000_000:
        raise ValueError("Invalid archive interval")
    for k in range(3):
        try:
            if charge:
                charge(high - low)
            with requests.get(
                URL,
                headers={"Range": f"bytes={low}-{high - 1}", "Accept-Encoding": "identity"},
                stream=True,
                timeout=(10, 35),
            ) as r:
                if r.status_code in (500, 502, 503, 504):
                    raise requests.ConnectionError()
                if (
                    r.status_code != 206
                    or r.headers.get("Content-Range") != f"bytes {low}-{high - 1}/{SIZE}"
                ):
                    raise ValueError("Invalid range response " + str(r.status_code))
                raw = r.raw.read(high - low)
                if len(raw) == high - low:
                    return raw
        except (requests.RequestException, urllib3.exceptions.HTTPError, OSError):
            time.sleep(2**k)
    raise RuntimeError("Transfer interrupted; retry with the same cache")


def pinned(root, key):
    path = root / key
    if not path.exists():
        if key.endswith(".bin"):
            raw = get(START, SIZE)
        else:
            import requests

            with requests.get(REPO + key[3:], stream=True, timeout=20) as r:
                r.raise_for_status()
                raw = r.raw.read(50000)
        if sha(raw) != PINS[key]:
            raise ValueError("Unexpected upstream contents")
        save(path, raw)
    raw = path.read_bytes()
    if sha(raw) != PINS[key]:
        raise ValueError("Catalog integrity mismatch")
    return raw


def index(root):
    events = {}
    for filename, source in [("ts-fire_all.csv", "GlobFire"), ("ts-fire_all_test.csv", "MODIS_BA_2021")]:
        for row in csv.DictReader(io.StringIO(pinned(root, filename).decode())):
            identity = row["Id"]
            west, north = float(row["lon"]), float(row["lat"])
            start, end = map(date.fromisoformat, (row["start_date"], row["end_date"]))
            if (
                identity in events
                or not -130 < west < -60
                or not 23 < north < 51
                or start > end
                or not identity.replace("_", "").isalnum()
            ):
                raise ValueError("Unexpected event row")
            events[identity] = dict(
                id=identity,
                source=source,
                lon=west,
                lat=north,
                from_day=start.isoformat(),
                to_day=end.isoformat(),
                members=[],
            )
    seen = set()
    with zipfile.ZipFile(Tail(pinned(root, "ts-central.bin"))) as z:
        for entry in z.infolist():
            parts = entry.filename.split("/")
            if len(parts) != 4 or parts[0] != "ts-satfire" or parts[1] not in events:
                continue
            _, identity, sensor, name = parts
            if sensor not in ("VIIRS_Day", "VIIRS_Night"):
                continue
            day = date.fromisoformat(name[:10]).isoformat()
            if (
                name != day + "_" + sensor + ".tif"
                or entry.filename in seen
                or entry.compress_type != 8
                or entry.flag_bits & 1
                or not 0 < entry.file_size < 32_000_000
            ):
                raise ValueError("Invalid VIIRS entry")
            seen.add(entry.filename)
            event = events[identity]
            if event["from_day"] <= day <= event["to_day"]:
                event["members"].append(
                    dict(
                        day=day,
                        product=sensor,
                        path=entry.filename,
                        start=entry.header_offset,
                        compressed=entry.compress_size,
                        size=entry.file_size,
                        crc32=entry.CRC,
                    )
                )
    return events


def targets(events):
    for k, entry in enumerate(sorted(events.values(), key=lambda e: e["id"])):
        days = sorted([m for m in entry["members"] if m["product"] == "VIIRS_Day"], key=lambda m: m["day"])
        nights = sorted(
            [m for m in entry["members"] if m["product"] == "VIIRS_Night"], key=lambda m: m["day"]
        )
        if days and nights and days[0]["day"] < nights[-1]["day"]:
            for member in (days[0], nights[-1]):
                yield entry["id"], member, k in (0, 75, 160)


def unpack(packet, member, full):
    if packet[:4] != b"PK\x03\x04" or struct.unpack_from("<H", packet, 8)[0] != 8:
        raise ValueError("Expected deflated TIFF")
    n, extra = struct.unpack_from("<HH", packet, 26)
    if packet[30 : 30 + n].decode() != member["path"]:
        raise ValueError("Mismatched member path")
    pos = 30 + n + extra
    stream = zlib.decompressobj(-15)
    data = stream.decompress(
        packet[pos : pos + member["compressed"]], member["size"] + 1 if full else 262144
    )
    if full and (not stream.eof or len(data) != member["size"] or zlib.crc32(data) != member["crc32"]):
        raise ValueError("Full member verification failed")
    return data


def fetch(root, events, workers):
    dest = root / "ts-evidence"
    dest.mkdir(exist_ok=True)
    tasks = list(targets(events))

    def worker(task):
        identity, member, full = task
        name = sha(member["path"].encode())
        cache = dest / (name + ".bin")
        if not cache.exists():
            start = member["start"]
            end = start + min(member["compressed"] + 512, 10_000_000 if full else 32768)
            raw = get(start, end)
            unpack(raw, member, full)
            save(cache, raw)
        return identity

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, _ in enumerate(pool.map(worker, tasks), 1):
            save(root / "ts-progress.json", dict(checked=i, expected=len(tasks)))


def bounds(event, scale, tie, width, height):
    sx, sy, _ = scale
    x, y, _, lon, lat, _ = tie
    left, top = lon - sx * x, lat + sy * y
    bottom, right = top - sy * height, left + sx * width
    if not (
        -180 <= left <= event["lon"] <= right <= 180
        and -90 <= bottom <= event["lat"] <= top <= 90
        and 0 < sx < 0.01
        and 0 < sy < 0.01
    ):
        raise ValueError("Event reference point outside TIFF")
    return [left, bottom, right, top]


def georef(header, event, member, *, full=False):
    import tifffile

    with tifffile.TiffFile(io.BytesIO(header)) as tif:
        page = tif.pages[0]
        tags = page.tags
        values = tags[34735].value
        keys = {values[n]: values[n + 1 : n + 4] for n in range(4, len(values), 4)}
        if (
            keys.get(2048) != (0, 1, 4326)
            or keys.get(1024) != (0, 1, 2)
            or keys.get(1025) != (0, 1, 1)
            or 34264 in tags
        ):
            raise ValueError("Expected EPSG:4326 pixel-area raster")
        channels = 8 if member["product"] == "VIIRS_Day" else 2
        layout_ok = page.samplesperpixel == channels
        if (
            page.dtype.name != "float32"
            or not page.dataoffsets
            or any(
                offset <= 0 or count <= 0 or offset + count > member["size"]
                for offset, count in zip(page.dataoffsets, page.databytecounts)
            )
        ):
            raise ValueError("Unexpected VIIRS raster layout")
        bbox = bounds(event, tags[33550].value, tags[33922].value, page.imagewidth, page.imagelength)
        pixels = None
        if full:
            import numpy as np

            if not layout_ok or page.imagewidth > 1000 or page.imagelength > 1000:
                raise ValueError("Unexpected full TIFF dimensions")
            pixels = int(np.isfinite(page.asarray(maxworkers=1)).sum())
            if not pixels:
                raise ValueError("No finite values in TIFF")
        return {
            "bounds_wgs84": bbox,
            "shape": list(page.shape),
            "channel_count_ok": layout_ok,
            "decoded_finite_values": pixels,
        }


def report(root, events):
    rows = []
    tasks = list(targets(events))
    verified = defaultdict(list)
    size = 0
    full_count = 0
    for identity, member, full in tasks:
        name = sha(member["path"].encode())
        file = root / "ts-evidence" / (name + ".bin")
        if not file.exists():
            continue
        packet = file.read_bytes()
        data = unpack(packet, member, full)
        check = georef(data, events[identity], member, full=full)
        verified[identity].append(
            dict(
                path=member["path"],
                bytes=len(packet),
                packet_sha256=sha(packet),
                full_crc32_verified=full,
                **check,
            )
        )
        size += len(packet)
        full_count += int(full)
    for identity, event in sorted(events.items()):
        rows.append(dict(**event, evidence=verified.get(identity, [])))
    summary = dict(
        author_ids=len(events),
        eligible_pairs=len(tasks) // 2,
        checked_pairs=sum(len(items) == 2 for items in verified.values()),
        standard_pairs=sum(
            len(items) == 2 and all(m["channel_count_ok"] for m in items) for items in verified.values()
        ),
        quarantine=sorted(
            k for k, items in verified.items() if any(not m["channel_count_ok"] for m in items)
        ),
        sources={
            s: sum(row["source"] == s and len(row["evidence"]) == 2 for row in rows)
            for s in sorted({row["source"] for row in rows})
        },
        in_window_members=sum(len(row["members"]) for row in rows),
        checked_headers=sum(map(len, verified.values())),
        full_crc32_verified=full_count,
        packet_bytes=size,
        archive_url=URL,
        metadata=REPO,
        sha256=PINS,
        matched_figlib_ids=0,
        classified_active_fire=None,
        complete=bool(tasks) and sum(map(len, verified.values())) == len(tasks),
    )
    save(root / "ts-catalog.json", rows)
    summary["catalog_sha256"] = sha((root / "ts-catalog.json").read_bytes())
    save(root / "ts-summary.json", summary)
    return summary


CATALOG_SHA = "13188cad5df1f15b5b5f78b618c7252562f696ae591218a816b941c901408dac"


def pixel_tasks(root, events):
    summary = json.loads((root / "ts-summary.json").read_bytes())
    if (
        summary.get("catalog_sha256") != CATALOG_SHA
        or sha((root / "ts-catalog.json").read_bytes()) != CATALOG_SHA
    ):
        raise ValueError("Unverified packet index")
    quarantine = {
        row["id"]
        for row in json.loads((root / "ts-catalog.json").read_bytes())
        if any(not e["channel_count_ok"] for e in row["evidence"])
    }
    return [item for item in targets(events) if item[0] not in quarantine]


def fetch_pixels(root, events, workers):
    jobs = pixel_tasks(root, events)
    dest = root / "ts-pixels"
    dest.mkdir(exist_ok=True)
    ledger = root / "ts-budget.json"
    lock = threading.Lock()

    def reserve(n):
        with lock:
            total = json.loads(ledger.read_bytes())["reserved"] if ledger.exists() else 41_000_000
            if total + n > 1_500_000_000:
                raise ValueError("Download limit exceeded")
            save(ledger, dict(reserved=total + n))

    def worker(task):
        identity, member, full = task
        if full:
            return
        name = sha(member["path"].encode()) + ".bin"
        path = dest / name
        if path.exists():
            return
        prefix = (root / "ts-evidence" / name).read_bytes()
        n, extra = struct.unpack_from("<HH", prefix, 26)
        length = 30 + n + extra + member["compressed"]
        start = member["start"]
        tail = get(start + len(prefix), start + length, reserve) if len(prefix) < length else b""
        unpack(prefix + tail, member, True)
        save(path, tail)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, _ in enumerate(pool.map(worker, jobs), 1):
            save(root / "ts-download.json", dict(checked=i, expected=len(jobs)))


def assign_overlap_groups(rows):
    """Keep overlapping event windows and observed footprints together when splitting."""
    ids = {x["id"]: x["id"] for x in rows}

    def overlaps(a, b):
        return max(a[0], b[0]) <= min(a[2], b[2]) and max(a[1], b[1]) <= min(a[3], b[3])

    for i, x in enumerate(rows):
        for y in rows[:i]:
            if max(x["from_day"], y["from_day"]) > min(x["to_day"], y["to_day"]):
                continue
            if any(
                overlaps(a["bounds_wgs84"], b["bounds_wgs84"]) for a in x["frames"] for b in y["frames"]
            ):
                a, b = sorted((ids[x["id"]], ids[y["id"]]))
                ids = {k: (a if v == b else v) for k, v in ids.items()}
    for x in rows:
        x["overlap_group"] = ids[x["id"]]


def array_file(root, name, data):
    import numpy as np

    path = root / name
    buf = io.BytesIO()
    np.save(buf, np.ascontiguousarray(data, dtype="<f4"), allow_pickle=False)
    raw = buf.getvalue()
    digest = sha(raw)
    if path.exists():
        if sha(path.read_bytes()) != digest:
            raise ValueError("Cached array differs: " + name)
    else:
        save(path, raw)
    return dict(file=name, shape=list(data.shape), sha256=digest)


def split_bands(data, product):
    import numpy as np

    if data.ndim != 3 or product not in ("VIIRS_Day", "VIIRS_Night"):
        raise ValueError("Expected HWC VIIRS raster")
    day = product == "VIIRS_Day"
    if data.shape[-1] != (8 if day else 2):
        raise ValueError("Unexpected channel count")
    inputs = data[..., :6] if day else data
    thermal = inputs[..., 3:5] if day else inputs
    observable = (np.isfinite(thermal) & (thermal > 0)).all(axis=-1)
    return inputs, observable, data[..., 6:] if day else None


def export_pixels(root, events):
    import numpy as np
    import tifffile

    jobs = pixel_tasks(root, events)
    rows = {}
    labels = []
    raw_bytes = 0
    for name in ("ts-inputs", "ts-labels"):
        (root / name).mkdir(exist_ok=True)
    for identity, member, full in jobs:
        key = sha(member["path"].encode())
        packet = (root / "ts-evidence" / (key + ".bin")).read_bytes()
        if not full:
            tail = root / "ts-pixels" / (key + ".bin")
            if not tail.exists():
                raise ValueError("Missing pixel data for " + identity)
            packet += tail.read_bytes()
        raw_bytes += len(packet)
        raw = unpack(packet, member, True)
        event = events[identity]
        geo = georef(raw, event, member)
        if max(geo["shape"]) > 1000 or not geo["channel_count_ok"]:
            raise ValueError("Unverified shape")
        with tifffile.TiffFile(io.BytesIO(raw)) as tif:
            a = tif.pages[0].asarray(maxworkers=1)
        inputs, observable, masks = split_bands(a, member["product"])
        row = rows.setdefault(identity, {k: v for k, v in event.items() if k != "members"})
        frame = array_file(root, "ts-inputs/" + key + ".npy", inputs)
        frame.update(
            key=key,
            day=member["day"],
            product=member["product"],
            bounds_wgs84=geo["bounds_wgs84"],
            thermal_pixels=int(observable.sum()),
        )
        row.setdefault("frames", []).append(frame)
        audit = dict(
            id=identity,
            key=key,
            path=member["path"],
            tiff_sha256=sha(raw),
            labeled_pixels=None,
            thermal_labeled_pixels=None,
        )
        if masks is not None:
            audit.update(array_file(root, "ts-labels/" + key + ".npy", masks))
            mask = np.isfinite(masks[..., 0]) & (masks[..., 0] > 0)
            audit.update(
                labeled_pixels=int(mask.sum()), thermal_labeled_pixels=int((mask & observable).sum())
            )
        labels.append(audit)
    inputs = list(rows.values())
    assign_overlap_groups(inputs)
    expected = {
        "ts-inputs.json": "2b05062ffdc8f559d9a7be6e2eb065ccbaa217a404a0975140cd9ae88d30c77f",
        "ts-labels.json": "b09df87fbea93016a7b522bce12fd03bef4dfd57a3dbcd8eb87287b87b824429",
    }
    for filename, records in (("ts-inputs.json", inputs), ("ts-labels.json", labels)):
        encoded = json.dumps(records, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
        if sha(encoded) != expected[filename]:
            raise ValueError("Pinned export mismatch: " + filename)
        save(root / filename, encoded)
    pairs = {
        x["id"] for x in inputs if len(x["frames"]) == 2 and all(f["thermal_pixels"] for f in x["frames"])
    }
    marked = {x["id"] for x in labels if x["thermal_labeled_pixels"]}
    # This narrower diagnostic identifies shared acquisition pixels, not independent fires.
    acquisitions = [
        dict(x, frames=x["frames"][:1], from_day=x["frames"][0]["day"], to_day=x["frames"][0]["day"])
        for x in inputs
    ]
    assign_overlap_groups(acquisitions)
    summary = dict(
        pairs=len(inputs),
        crc_verified=len(labels),
        member_bytes=raw_bytes,
        with_thermal_pair=len(pairs),
        with_day_af=sum(bool(x["labeled_pixels"]) for x in labels),
        with_day_af_and_thermal=len(marked),
        with_day_af_and_both_thermal=len(marked & pairs),
        marked_thermal_pixels=sum(x["thermal_labeled_pixels"] or 0 for x in labels),
        marked_acquisition_days=len({x["from_day"] for x in acquisitions if x["id"] in marked}),
        marked_day_footprints=len({x["overlap_group"] for x in acquisitions if x["id"] in marked}),
        overlap_groups=len({x["overlap_group"] for x in inputs}),
        marked_pair_groups=len({x["overlap_group"] for x in inputs if x["id"] in marked & pairs}),
        missing_thermal=sorted(set(rows) - pairs),
        inputs_sha256=sha((root / "ts-inputs.json").read_bytes()),
        labels_sha256=sha((root / "ts-labels.json").read_bytes()),
    )
    save(root / "ts-pixel-summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--cached", action="store_true", help="Strictly offline recheck")
    parser.add_argument(
        "--pixels", action="store_true", help="Export standard-layout pairs to separate arrays"
    )
    args = parser.parse_args()
    args.root.mkdir(exist_ok=True, parents=True)
    if args.cached and not all((args.root / key).exists() for key in PINS):
        parser.error("Missing pinned sources")
    events = index(args.root)
    if not args.cached:
        fetch(args.root, events, args.workers)
    result = report(args.root, events)
    if result["complete"] and result["catalog_sha256"] != CATALOG_SHA:
        raise ValueError("Catalog digest mismatch")
    if args.pixels and result["complete"]:
        if not args.cached:
            fetch_pixels(args.root, events, args.workers)
        result["pixels"] = export_pixels(args.root, events)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
