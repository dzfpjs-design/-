"""One held-out HPWREN archive day. No inference, annotation or live image access."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from scripts.fire_watchday import CDN, CREDIT, LICENSE, ZONE

HOME = "原始时序留出"
DATE, CAMERA = "20261211", "blkrc-n"
SITE = CAMERA.split("-")[0]
GROUP = f"{DATE}_{CAMERA}-mobo-c"
SOURCE = f"{CDN}hpwren-cameras/{CAMERA}-mobo-c/{DATE[:4]}/{DATE}/"
CAP = 1_590_000_000


def clock(raw, q):
    """Missing minutes remain missing. Reject duplicates and out-of-sequence records."""
    lines = raw.decode("ascii").splitlines()
    if not 1 <= q <= 8 or not 0 < len(lines) <= 180:
        raise ValueError("Invalid segment size")
    stamps = []
    previous = -1
    for line in lines:
        if not re.fullmatch(r"[0-9]{10}\.jpg", line):
            raise ValueError("Bad source filename")
        stamp = int(line[:-4])
        t = datetime.fromtimestamp(stamp, ZONE)
        minute = t.hour*60 + t.minute
        if t.strftime("%Y%m%d") != DATE or t.hour//3+1 != q or minute <= previous:
            raise ValueError("Wrong source day, segment or minute order")
        stamps.append(stamp)
        previous = minute
    return stamps


def sources(folder, q, session):
    from scripts import fire_season_archive as archive

    segment = archive.name((CAMERA, DATE, q))
    directory = folder/segment
    items = []
    for fname, cap in ((segment+".txt", 5500), (f"Q{q}.mp4", 180*1024**2)):
        path = directory/fname
        if path.exists():
            raw = path.read_bytes()
        else:
            if session is None:
                raise FileNotFoundError(path)
            time.sleep(2)
            with session.get(SOURCE+fname, stream=True, timeout=(12, 110), allow_redirects=False,
                             headers={"Accept-Encoding": "identity"}) as res:
                size = int(res.headers.get("Content-Length", 0))
                if res.status_code != 200 or not 0 < size <= cap:
                    raise ValueError(f"Unexpected archive response for {fname}: HTTP {res.status_code}")
                # Reserve before reading. Interrupted attempts count towards the limit.
                from scripts.fire_external_fetch import save
                budget = folder/"reserved.json"
                spent = json.loads(budget.read_bytes()) if budget.exists() else 0
                if spent + size > CAP:
                    raise ValueError("Archive download budget exceeded")
                save(budget, spent+size)
                raw = res.raw.read(size+1)
                if len(raw) != size:
                    raise ValueError("Truncated recording")
        if not 0 < len(raw) <= cap:
            raise ValueError("Invalid recording length")
        if fname.endswith(".txt"):
            times = clock(raw, q)
        elif raw[4:8] != b"ftyp":
            raise ValueError("Not an MP4 recording")
        items.append(dict(url=SOURCE+fname, bytes=len(raw), sha=archive.store(path, raw)))
    pin = archive.seal(directory/"source.json",
                       dict(credit=CREDIT, license=LICENSE, items=items, local=str(ZONE)))
    return directory, times, pin


def collect(root, fetch=False):
    import cv2
    import requests
    from scripts import fire_season_archive as archive

    cv2.setNumThreads(1)
    folder = root/HOME
    plan = archive.seal(folder/"plan.json", dict(group=GROUP, source=SOURCE, local=str(ZONE),
                         segments=list(range(1, 9)), status="unknown", credit=CREDIT, license=LICENSE))
    segments, frames = [], []
    with requests.Session() as session:
        for q in range(1, 9):
            directory, times, pin = sources(folder, q, session if fetch else None)
            batch = archive.decode(directory, times, pin, (CAMERA, DATE, q))
            frames.extend(batch)
            segments.append(dict(segment=directory.name, source=pin,
                                 index=archive.digest((directory/"frames.json").read_bytes())))
            print(directory.name, len(batch), flush=True)
    sha = archive.seal(folder/"inputs.json", frames)
    print(sha, archive.seal(folder/"receipt.json", dict(plan=plan, segments=segments, inputs=sha)))


RECEIPT = "39652aff977e4c08e5663579ed69d7d6073f07b6af947fb28b48b85a76e7adbc"

def checked(path, sha):
    from hashlib import sha256
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != sha:
        raise ValueError(f"Archive mismatch: {path.name}")
    return raw


def verify_rows(folder, rows, times):
    seen = set()
    for frame, stamp in zip(rows, times, strict=True):
        local = datetime.fromtimestamp(stamp, ZONE)
        segment = f"{GROUP}_Q{local.hour//3+1}"
        filename = f"{segment}/frames/{stamp}.jpg"
        path = folder/filename
        if (set(frame) != {"group", "site", "stamp", "size", "file", "digest"} or
                frame["stamp"] != stamp or frame["group"] != GROUP or frame["site"] != SITE or
                frame["size"] != [1536, 1024] or frame["file"] != filename or
                frame["digest"] in seen or not path.resolve().is_relative_to(folder.resolve())):
            raise ValueError("Wrong frame, order, geometry or duplicate")
        checked(path, frame["digest"])
        seen.add(frame["digest"])


def dataset(root):
    """Verify all source links and JPEG bytes without decoding or loading a model."""
    folder = Path(root)/HOME
    receipt = json.loads(checked(folder/"receipt.json", RECEIPT))
    checked(folder/"plan.json", receipt["plan"])
    frames = json.loads(checked(folder/"inputs.json", receipt["inputs"]))
    indexed, times = [], []
    for q, item in enumerate(receipt["segments"], 1):
        slug = f"{GROUP}_Q{q}"
        if item["segment"] != slug:
            raise ValueError("Unexpected camera or segment")
        directory = folder/slug
        source = json.loads(checked(directory/"source.json", item["source"]))
        document = json.loads(checked(directory/"frames.json", item["index"]))
        if document["source"] != item["source"] or document["original_size"] != [3072, 2048]:
            raise ValueError("Source identity changed")
        meta, video = source["items"]
        if meta["url"] != SOURCE+slug+".txt" or video["url"] != SOURCE+f"Q{q}.mp4":
            raise ValueError("Unexpected source URL")
        times.extend(clock(checked(directory/(slug+".txt"), meta["sha"]), q))
        checked(directory/f"Q{q}.mp4", video["sha"])
        indexed.extend(document["frames"])
    if len(receipt["segments"]) != 8 or frames != indexed:
        raise ValueError("Partial day or changed manifest")
    verify_rows(folder, frames, times)
    return folder, frames


PREVIOUS = ("烟羽专用训练/history/train.json", "烟羽专用训练/history/valid.json",
            "烟羽专用训练/history/timeline.json", "新增序列/hpwren/inputs.json",
            "首分钟补标/extra/inputs.json", "连续值守对照/inputs.json",
            "连续值守对照/20261204/inputs.json")


def independent(root, frames):
    """Use source inventories only, never model results or annotations."""
    from hashlib import sha256

    old, pins = [], {}
    season = root/"季节值守/固定机位"
    paths = [root/f for f in PREVIOUS] + sorted(season.glob("*-mobo-c_Q?/frames.json"))
    for path in paths:
        raw = path.read_bytes()
        pins[str(path.relative_to(root))] = sha256(raw).hexdigest()
        records = json.loads(raw)
        old.extend(records if isinstance(records, list) else records["frames"])
    sites = {r["site"] for r in old}
    days = {datetime.fromtimestamp(r["stamp"], ZONE).strftime("%Y%m%d") for r in old}
    for path in sorted(season.glob("*-mobo-c_Q?/*.txt")):
        day, camera = path.parent.name.split("_")[:2]
        pins[str(path.relative_to(root))] = sha256(path.read_bytes()).hexdigest()
        sites.add(camera.split("-")[0])
        days.add(day)
    if SITE in sites or DATE in days or {r["digest"] for r in frames}.intersection(r["digest"] for r in old):
        raise ValueError("Previously used station, date or image")
    return dict(sources=pins, images=len(old), stations=len(sites), dates=len(days))


INVENTORY = "53d42b55a4e31acfa97e5e91dd617177101d5513ac14b6b73f9595c11b7deb7f"


def audit(root):
    from scripts.fire_feature_maps import seal

    folder, frames = dataset(root)
    summary = independent(root, frames)
    if seal(folder/"inventory.json", summary) != INVENTORY:
        raise ValueError("Previous source inventories differ from the original comparison")
    minutes = set()
    for frame in frames:
        t = datetime.fromtimestamp(frame["stamp"], ZONE)
        minutes.add(t.hour*60+t.minute)
    return dict(group=GROUP, frames=len(frames), missing_minutes=sorted(set(range(1440))-minutes),
                previous_images=summary["images"], previous_stations=summary["stations"],
                previous_dates=summary["dates"])


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true", help="Restore missing source files only")
    args = parser.parse_args()
    if args.fetch:
        collect(args.root, True)
    print(json.dumps(audit(args.root)))
