"""Collect the ALERTWildfire source in Wildfires2025. No model, training, or inferred labels."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import os
import re
from threading import Lock
from zipfile import crc32

from scripts import fire_external_fetch as archive
from scripts.fire_fesb import seal


HOME = "待核独立视频-1218"
CARD = "a517c13772a00fc9301047832fa4942e776eba81f5390f7983e9b759bf7ff5ca"
VIDEOS = "2831af53eade8aa3683941a116a8cf13822f8ffd4562c681ddc4a6446f8f1014"
SPLITS = ("train", "val", "test")
PATTERN = re.compile(r"(awf_[a-z0-9_-]+)_(\d{4}_\d\d_\d\dT\d\d_\d\d_\d\d)", re.I)


def inventory(z):
    """Official split/view/day from file names. Angles and missing sidecars stay distinct."""
    rows, labels = [], set()
    for name in z.NameToInfo:
        if not name.lower().startswith("pyronear2025/data/") or "/awf_" not in name.lower():
            continue
        f = Path(name)
        if f.suffix == ".txt":
            labels.add(name)
            continue
        if f.suffix != ".jpg":
            continue
        m = PATTERN.fullmatch(f.stem)
        if not m or len(f.parts) != 5 or f.parts[2] not in SPLITS or m[1].lower() != f.parts[3].lower():
            raise ValueError("Unknown ALERTWildfire member")
        t = datetime.strptime(m[2], "%Y_%m_%dT%H_%M_%S")
        site = re.sub(r"X-?\d+$", "", m[1]).lower()
        label = str(f.parent/"labels"/(f.stem+".txt"))
        rows.append(dict(group=f"{t:%Y%m%d}_{m[1]}", time=t.isoformat(), site=site,
                         split=f.parts[2], image=name, label=label if label in z.NameToInfo else None))
    rows.sort(key=lambda r: (r["group"], r["time"]))
    if (len(rows) != 3927 or len(labels) != 3579 or labels != {r["label"] for r in rows if r["label"]}
            or len({(r["group"], r["time"]) for r in rows}) != len(rows)):
        raise ValueError("Unexpected inventory, unpaired label or repeated timestamp")
    return rows


def member(name):
    return Path("objects")/(archive.sha(name.encode())+Path(name).suffix)


def verified(root, info):
    raw = (root/member(info.filename)).read_bytes()
    if len(raw) != info.file_size or crc32(raw) != info.CRC:
        raise ValueError("Corrupt member: "+info.filename)
    return raw


def collect(root, z, rows):
    chunks = []
    for name in sorted((r[k] for r in rows for k in ("image", "label") if r[k]),
                       key=lambda name: z.getinfo(name).header_offset):
        info = z.getinfo(name)
        if (info.file_size > 400_000 or info.compress_size > 400_000 or
                info.compress_type not in (0, 8) or info.flag_bits & 1):
            raise ValueError("Unexpected zip entry")
        if (root/member(name)).exists():
            verified(root, info)
            continue
        start, end = info.header_offset, info.header_offset+info.compress_size+512
        if chunks and start <= chunks[-1][1]+512 and end-chunks[-1][0] <= 10_000_000:
            chunks[-1][1] = max(end, chunks[-1][1])
            chunks[-1][2].append(info)
        else:
            chunks.append([start, end, [info]])
    (root/"objects").mkdir(exist_ok=True)
    guard = Lock()

    def transfer(chunk):
        start, end, entries = chunk
        data = archive.request(root, start, end)
        with guard:
            z.fp = archive.Segment(start, data)
            for info in entries:
                raw = z.read(info)
                archive.save(root/member(info.filename), raw)
    with ThreadPoolExecutor(3) as pool:
        for n, _ in enumerate(pool.map(transfer, chunks), 1):
            archive.save(root/"progress.json", dict(complete=n, segments=len(chunks)))


def acquire(root, fetch=False):
    for filename, sha in (("README.md", CARD), ("videos-README.md", VIDEOS)):
        if archive.sha((root/filename).read_bytes()) != sha:
            raise ValueError("Dataset license or description changed")
    with archive.archive(root) as z:
        rows = inventory(z)
        plan = dict(source=archive.URL, central_sha=archive.CENTRAL_SHA, license="Apache-2.0",
                    credit="Pyronear Wildfires2025 / ALERTWildfire USA", frames=rows)
        pin = seal(root/"plan.json", plan)
        if pin != PLAN:
            raise ValueError("Frozen AWF member selection changed")
        if fetch:
            collect(root, z, rows)
        return pin

FIGLIB = ("样本库/frames", "新增序列/hpwren/frames", "首分钟补标/extra/frames",
          "独立首烟/frames", "独立首烟/raw")


def small_hash(raw):
    """64-bit perceptual comparison. Screening only, never a proof of event independence."""
    import cv2
    import numpy as np
    gray = cv2.imdecode(np.frombuffer(raw, np.uint8),
                        cv2.IMREAD_REDUCED_GRAYSCALE_8 | cv2.IMREAD_IGNORE_ORIENTATION)
    if gray is None:
        raise ValueError("Invalid JPEG")
    low = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)
    dct = cv2.dct(low.astype(np.float32))[:8, :8]
    return int.from_bytes(np.packbits(dct > np.median(dct)).tobytes(), "big")


def earlier(root, rebuild=False):
    import cv2
    file = root/"figlib-hashes.json"
    if rebuild or not file.exists():
        cv2.setNumThreads(1)
        rows = sorted(p for d in FIGLIB for p in (root.parent/d).rglob("*.jpg"))
        if len(rows) != 8520:
            raise ValueError("Earlier FIgLib inventory changed")
        def encode(p):
            raw = p.read_bytes()
            return archive.sha(raw), small_hash(raw)
        with ThreadPoolExecutor(2) as pool:
            seal(file, sorted(pool.map(encode, rows)))
    return archive.sha(file.read_bytes())


PLAN = "ebed3e691d8d3c30a88e91d68402ec74d006802d06ee7d22e66fe10261c61f00"
PRIOR = "2a5733fd17d5717321d00d38638cb9cd929960dabe50d145f16186baa0c4f272"
CATALOG = "744278c2307f57aae4b727876d8a72a538d3ff448a3ceffef7331aab049babf2"
GAP = 150


def boxes(raw):
    """Class 0 in the released AWF labels. Keep all boxes and never fill gaps."""
    from scripts.fire_external import annotation
    lines = [s.split() for s in raw.decode("ascii").splitlines() if s.strip()]
    if not lines or any(fields[0] != "0" for fields in lines):
        raise ValueError("Unexpected empty label or non-smoke class")
    # The older French parser expects class 1. Reuse only its strict YOLO geometry conversion.
    return annotation("\n".join("1 "+" ".join(fields[1:]) for fields in lines))


def prepare(root, z, rebuild=False):
    import cv2
    import numpy as np

    if earlier(root, rebuild) != PRIOR:
        raise ValueError("Check previous FIgLib inventory")
    prior = json.loads((root/"figlib-hashes.json").read_bytes())
    known, patterns = set(x for x, _ in prior), set(h for _, h in prior)
    catalog = root.parent/"外部烟羽"/"wildfires2025.meta.json"
    if archive.sha(catalog.read_bytes()) != CATALOG:
        raise ValueError("Changed Wildfires2025 catalog")
    still = {Path(r["rfilename"]).name.lower():r["rfilename"]
             for r in json.loads(catalog.read_bytes())["siblings"]
             if "/awf_" in r["rfilename"].lower() and r["rfilename"].lower().endswith(".jpg")}
    other = {(obj.CRC, obj.file_size) for obj in z.infolist() if obj.filename.endswith(".jpg")
             and obj.filename.startswith("pyronear2025/data/") and "/awf_" not in obj.filename.lower()}
    rows = json.loads((root/"plan.json").read_bytes())["frames"]
    cv2.setNumThreads(1)

    def check(r):
        info = z.getinfo(r["image"])
        image = verified(root, info)
        px = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        if px is None or px.shape[:2] not in ((720, 1280), (718, 1280)):
            raise ValueError("Invalid frame dimensions")
        raw = verified(root, z.getinfo(r["label"])) if r["label"] else None
        stamp = int((datetime.fromisoformat(r["time"])-datetime(1970, 1, 1)).total_seconds())
        frame = dict(site=r["site"], stamp=stamp, digest=archive.sha(image),
                     file=member(r["image"]).as_posix(), size=[px.shape[1], px.shape[0]])
        p = small_hash(image)
        nearest = min((h ^ p).bit_count() for h in patterns)
        details = dict(digest=frame["digest"], pixels=archive.sha(px.tobytes()), nearest_phash=nearest,
                       static_listing=still.get(Path(r["image"]).name.lower()), image=r["image"],
                       label=r["label"], label_sha=archive.sha(raw) if raw is not None else None)
        if (info.CRC, info.file_size) in other or frame["digest"] in known:
            raise ValueError("Same image found in other video sources")
        label = dict(split=r["split"], time=r["time"], view_day=r["group"],
                     annotation_state="annotated" if raw is not None else "missing",
                     truth=boxes(raw) if raw is not None else [])
        return frame, details, label

    inputs, metadata, manifest = [], [], []
    previous, n = None, 0
    with ThreadPoolExecutor(2) as workers:
        for frame, detail, label in workers.map(check, rows):
            # Split on acquisition gaps. A camera-day may contain several unrelated sequences.
            if not previous or label["view_day"] != previous["view_day"]:
                n = 1
            elif frame["stamp"]-previous["stamp"] > GAP or frame["size"] != previous["size"]:
                n += 1
            frame["group"] = f"{label['view_day']}_s{n:03d}"
            previous = dict(**frame, **label)
            inputs.append(frame)
            metadata.append(detail)
            manifest.append(previous)
    if (len({r["digest"] for r in inputs}) != len(rows) or
            len({r["pixels"] for r in metadata}) != len(rows)):
        raise ValueError("Repeated digest or decoded pixels")
    ordered = sorted(zip(inputs, metadata, manifest, strict=True), key=lambda r:(r[0]["group"], r[0]["stamp"]))
    inputs, metadata, manifest = zip(*ordered, strict=True)
    return {name:seal(root/(name+".json"), items) for name, items in
            (("inputs", inputs), ("manifest", manifest), ("provenance", metadata))}


PINS = {
    "inputs": "7e70c1d8d3b76b50fe4b763a616c5992867e173457b026323ec9bfd56bc65b46",
    "manifest": "e3801e30807c8dd8ccbb76c5d1f3efab48a6e556cd23dc5bdc00ffb88a3989a0",
    "provenance": "b626eb31118522298b457c10013acae3efc8c6029dbfde44061030dd0726e7ea",
}
LICENSE = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def summary(root):
    """Summarize coverage. Neither missing labels nor camera-day keys establish ground truth."""
    def load(kind):
        raw = (root/(kind+".json")).read_bytes()
        if archive.sha(raw) != PINS[kind]:
            raise ValueError("Unverified manifest")
        return json.loads(raw)
    frames = load("manifest")
    details = load("provenance")
    sequences, sites = defaultdict(list), defaultdict(set)
    for r, ref in zip(frames, details, strict=True):
        if r["digest"] != ref["digest"]:
            raise ValueError("Unpaired archive label")
        sequences[r["group"]].append(r)
        sites[r["site"]].add(r["split"])
    def coverage(batches):
        rows = [r for rs in batches for r in rs]
        first, marked = Counter(), 0
        for rs in batches:
            i = next((j for j, r in enumerate(rs) if r["truth"]), None)
            if i is not None:
                first[i] += 1
                marked += sum(bool(r["truth"]) and r["stamp"]-rs[i]["stamp"] <= 60 for r in rs[i:])
        return dict(groups=len(batches), sites=len({r["site"] for r in rows}),
                    days=len({r["time"][:10] for r in rows}), view_days=len({r["view_day"] for r in rows}),
                    images=len(rows), labels=dict(Counter(r["annotation_state"] for r in rows)),
                    boxes=sum(len(r["truth"]) for r in rows),
                    split_images=dict(Counter(r["split"] for r in rows)),
                    missing_before_first_box={str(i):n for i, n in first.items()},
                    marked_within_60s_of_first_box=marked)
    return dict(source=archive.URL, license="Apache-2.0", card=CARD, videos=VIDEOS,
                credit="Pyronear Wildfires2025 / ALERTWildfire USA / University of Nevada, Reno",
                inventory=PLAN, receipts=PINS, figlib_comparison=PRIOR,
                clock="Filename wall seconds since 1970-01-01, timezone unconfirmed. Not UTC.",
                geometry="Class 0, normalized [left, top, right, bottom] per box; keep all native boxes.",
                groups="Same original view and filename day. Split at gaps >150 s or image size changes.",
                limits="No known pre-onset negatives or unique incident IDs. Missing is unknown.",
                all=coverage(list(sequences.values())),
                more_than_six=coverage([rs for rs in sequences.values() if len(rs) > 6]),
                across_splits=sorted(k for k, v in sites.items() if len(v) > 1),
                still_filenames=sum(bool(r["static_listing"]) for r in details),
                near_figlib=[r["image"] for r in details if r["nearest_phash"] <= 8])


def source_files(root, fetch):
    """Reuse only the pinned earlier directory, without writing in the old collection."""
    if fetch:
        root.mkdir(parents=True, exist_ok=True)
        directory = root/"archive-central.zip.tail"
        if not directory.exists():
            old = root.parent/"外部烟羽"/directory.name
            archive.save(directory, old.read_bytes())
        import requests
        hf = archive.URL.rsplit("/videos/", 1)[0]
        for file, url, pin in (
                ("README.md", hf+"/README.md", CARD),
                ("videos-README.md", hf+"/videos/README.md", VIDEOS),
                ("LICENSE-2.0.txt", "https://www.apache.org/licenses/LICENSE-2.0.txt", LICENSE)):
            if not (root/file).exists():
                with requests.get(url, timeout=(10, 30), stream=True) as res:
                    res.raise_for_status()
                    data = res.raw.read(100_000, decode_content=True)
                if archive.sha(data) != pin:
                    raise ValueError("Dataset card or license has changed")
                archive.save(root/file, data)
    if (not (root/"archive-central.zip.tail").is_file() or
            archive.sha((root/"LICENSE-2.0.txt").read_bytes()) != LICENSE):
        raise ValueError("Missing archive metadata or invalid Apache license")


def run(base, fetch=False, rebuild=False):
    root = base/HOME
    source_files(root, fetch)
    acquire(root, fetch)
    with archive.archive(root) as z:
        if prepare(root, z, rebuild) != PINS:
            raise ValueError("Rebuilt manifest differs from the original collection")
    report = summary(root)
    return seal(root/"summary.json", report)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="Private research root with the original FIgLib inventory")
    parser.add_argument("--fetch", action="store_true", help="Restore missing members from the pinned archive")
    parser.add_argument("--rebuild", action="store_true", help="Recheck every local FIgLib image")
    args = parser.parse_args()
    print(run(args.base, args.fetch, args.rebuild))
