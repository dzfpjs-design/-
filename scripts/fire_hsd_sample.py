"""Independent, fixed NOAA archive sample for Zhangzhou. No live pipeline or credentials."""
import argparse
from base64 import b64encode
import bz2
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from math import atan2, cos, degrees, floor, hypot, radians, sin, sqrt
import os
from pathlib import Path
from struct import pack, unpack_from
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request
from zlib import crc32

from scripts.fire_fesb import seal
from scripts.himawari_fire_sample import Segment, MJD

HOST = "https://noaa-himawari9.s3.amazonaws.com"
DATE = "20261218"
TIMES = ("0200", "0210", "0220", "0230")
BANDS = (7, 13)
LON, LAT = 117.65, 24.51
LIMIT = 8_000_000


class Direct(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("Unexpected S3 redirect")


def source(slot, band):
    if slot not in TIMES or band not in BANDS:
        raise ValueError("Not a registered sample")
    name = f"HS_H09_{DATE}_{slot}_B{band:02}_FLDK_R20_S0310.DAT.bz2"
    return name, f"{HOST}/AHI-L1b-FLDK/2026/12/18/{slot}/{name}"


def crc(raw):
    return b64encode(pack(">I", crc32(raw))).decode("ascii")


def collect(folder):
    from scripts.fire_external_fetch import save
    folder.mkdir(parents=True, exist_ok=True)
    opener = build_opener(ProxyHandler({}), Direct())
    for slot in TIMES:
        for band in BANDS:
            name, url = source(slot, band)
            path, meta = folder/name, folder/(name+".json")
            if meta.exists() and path.exists():
                verify_object(folder, slot, band)
                continue
            req = Request(url, headers={"x-amz-checksum-mode": "ENABLED", "Accept-Encoding": "identity"})
            start = datetime.now(timezone.utc)
            with opener.open(req, timeout=80) as response:
                n = int(response.headers.get("Content-Length", 0))
                if not 0 < n <= LIMIT or response.status != 200 or response.geturl() != url:
                    raise ValueError("Unexpected S3 response")
                raw = response.read(n+1)
                received = datetime.now(timezone.utc)
                checksum = response.headers.get("x-amz-checksum-crc32")
                if len(raw) != n or crc(raw) != checksum:
                    raise ValueError("S3 checksum or length mismatch")
                record = dict(url=url, sha256=sha256(raw).hexdigest(), bytes=n, crc32=checksum,
                              etag=response.headers["ETag"].strip('"'),
                              modified=parsedate_to_datetime(response.headers["Last-Modified"]).isoformat(),
                              requested=start.isoformat(), received=received.isoformat(), access="direct_https")
            if path.exists() and path.read_bytes() != raw:
                raise ValueError("Unpaired file differs from public object")
            if not path.exists():
                save(path, raw)
            if meta.exists():
                verify_object(folder, slot, band)
            else:
                seal(meta, record)
            print(slot, band, record["modified"], n, flush=True)


def verify_object(folder, slot, band):
    name, url = source(slot, band)
    meta = json.loads((folder/(name+".json")).read_bytes())
    file = folder/name
    if not 0 < file.stat().st_size == meta["bytes"] <= LIMIT or meta["url"] != url:
        raise ValueError("Invalid source reference")
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != meta["sha256"] or crc(raw) != meta["crc32"]:
        raise ValueError("Altered public sample")
    return meta, raw

ARCHIVE = "7709c5c5fb33c90483316bc28d1d30491091877ce053008e4c79a08527089dbc"


def cell(projection):
    lon, cf, lf, col, line, distance, major, minor = projection
    p, dl = radians(LAT), radians(LON-lon)
    k = (minor/major)**2
    n = major / sqrt(cos(p)**2 + k*sin(p)**2)
    x, y, z = n*cos(p)*cos(dl), n*cos(p)*sin(dl), n*k*sin(p)
    if distance*x <= major**2:
        raise ValueError("Not visible to the satellite")
    column = col + cf*degrees(atan2(y, distance-x)) / 65536
    row = line + lf*degrees(atan2(-z, hypot(distance-x, y))) / 65536
    return floor(column+.5), floor(row+.5)


def unpack(raw):
    # The genuine H09 sample has seven separately compressed bzip2 members.
    chunks, remaining = [], 7_000_000
    while raw:
        if len(chunks) >= 16 or not raw.startswith(b"BZh"):
            raise ValueError("Unexpected trailing data")
        decoder = bz2.BZ2Decompressor()
        chunk = decoder.decompress(raw, max_length=remaining+1)
        if not decoder.eof or not chunk or len(chunk) > remaining:
            raise ValueError("Truncated or oversized bzip2 member")
        chunks.append(chunk)
        remaining -= len(chunk)
        raw = decoder.unused_data
    if not chunks:
        raise ValueError("Missing bzip2 members")
    return b"".join(chunks), len(chunks)


def inspect(raw, slot, band):
    name, _ = source(slot, band)
    data, members = unpack(raw)
    segment = Segment(data, band)
    hhmm, start, end, created, header, body = unpack_from("<HdddII", data, 44)
    if (data[3:6] != b"\x0b\x00\x00" or data[6:22].rstrip(b"\0 ") != b"Himawari-9"
            or data[38:42] != b"FLDK" or data[78] != 0 or data[82:85] != b"1.3"
            or data[114:242].rstrip(b"\0 ") != name[:-4].encode()
            or hhmm != int(slot) or header != segment.offset or body+header != len(data)):
        raise ValueError("HSD product identity or operation flag mismatch")
    pos = 0
    for _ in range(6):
        pos += unpack_from("<H", data, pos+1)[0]
    if (data[pos+3:pos+5] != bytes([10, 3])
            or (segment.width, segment.height, segment.first) != (5500, 550, 1101)):
        raise ValueError("Wrong HSD geometry")
    col, line = cell(segment.projection)
    lat, lon = segment.coordinates(col, line)
    value = segment.value(col, line)
    if (col, line) != (1647, 1477) or value is None:
        raise ValueError("Unexpected or missing Zhangzhou sample")
    scan = datetime.fromisoformat(segment.timestamp(line))
    nominal = datetime.strptime(DATE+slot, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    if not (nominal <= MJD+timedelta(days=start) <= scan <= MJD+timedelta(days=end)
            < nominal+timedelta(minutes=10)):
        raise ValueError("HSD observation clock mismatch")
    return dict(slot=slot, band=band, nominal=nominal.isoformat(), observed=scan.isoformat(),
                created=(MJD+timedelta(days=created)).isoformat(), line=line, column=col,
                pixel_lon=lon, pixel_lat=lat, dn=value[0], members=members, expanded=len(data))


def manifest(folder):
    objects, delays, sources = [], [], []
    for slot in TIMES:
        pair = []
        for band in BANDS:
            meta, raw = verify_object(folder, slot, band)
            sources.append(meta["sha256"]+"  "+meta["url"]+"\n")
            pair.append(dict(**meta, **inspect(raw, slot, band)))
        a, b = [datetime.fromisoformat(x["observed"]) for x in pair]
        if abs((a-b).total_seconds()) > 1:
            raise ValueError("Unexpected band skew")
        available = max(datetime.fromisoformat(x["modified"]) for x in pair)
        delays.append(dict(slot=slot, modified=available.isoformat(),
                           nominal_seconds=(available-datetime.fromisoformat(pair[0]["nominal"])).total_seconds(),
                           scan_seconds=round((available-max(a, b)).total_seconds(), 3)))
        objects.extend(pair)
    if sha256("".join(sources).encode()).hexdigest() != ARCHIVE:
        raise ValueError("Original S3 objects changed")
    return dict(credit="JMA Himawari-9 AHI. Distributed via NOAA Open Data on AWS.",
                source="https://registry.opendata.aws/noaa-himawari/", sha256=ARCHIVE,
                longitude=LON, latitude=LAT, objects=objects, delays=delays)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--fetch", action="store_true", help="Fetch fixed sample from public S3")
    args = parser.parse_args()
    if args.fetch:
        collect(args.folder)
    doc = manifest(args.folder)
    if args.fetch:
        seal(args.folder/"manifest.json", doc)
    elif doc != json.loads((args.folder/"manifest.json").read_bytes()):
        raise ValueError("Changed acquisition record")
    print("manifest", sha256((args.folder/"manifest.json").read_bytes()).hexdigest())
    for item in doc["delays"]:
        print(item["slot"], item["nominal_seconds"], item["scan_seconds"])
