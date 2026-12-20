"""Build a small training-only supplement from the pinned AlterMundi SAINetset v8 release."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
from time import sleep

from scripts import fire_sai_source as source
from scripts.fire_sai_results import annotations
from scripts.fire_sai_source import require, encode, sha, store, verify

LABELS = "5b2ac5dd91b8c7869539295abdd0c7ded534867d33b93738acbfe5f95d87333d"
CAP = 90
MAX_AREA = .01


def candidates(records, labels):
    val = {h for f, _, _, h in records if f.startswith("data/val/images/")}
    seen, kept = {}, []
    for f, _, n, h in sorted(records):
        if not re.fullmatch(r"data/train/images/[0-9]+[.]jpe?g", f) or h in val:
            continue
        label = "data/train/labels/" + Path(f).stem + ".txt"
        oid, size = labels[label]
        require(re.fullmatch("[0-9a-f]{64}", h) and 0 < n <= 16_000_000, "Malformed image pin")
        require(re.fullmatch("[0-9a-f]{40}", oid) and 0 <= size <= 2048, "Malformed label pin")
        if not size:
            require(verify(b"", 0, oid), "Unverified empty label")
        if h in seen:
            require(seen[h] == oid, "Conflicting duplicate labels")
            continue
        seen[h] = oid
        kept.append(dict(image=f, digest=h, n=n, label=label, oid=oid, size=size))
    return kept


def inventory(root, index):
    records = source.catalog(index)
    require(sha((root/"files.json").read_bytes()) == source.INDEX, "Wrong validation index")
    card = (root/"README.md").read_bytes()
    _, oid, length, _ = next(r for r in records if r[0] == "README.md")
    require(verify(card, length, oid) and b"license: cc-by-4.0" in card, "Wrong dataset card")
    labels = {r["rfilename"]: [r["blobId"], r["size"]] for r in json.loads(index)["siblings"]
              if r["rfilename"].startswith("data/train/labels/")}
    require(sha(encode(labels)) == LABELS, "Wrong training labels")
    return candidates(records, labels)


def fetch(job):
    import requests
    path, name, size, token = job
    require(not path.is_symlink(), "Unexpected link")
    if path.exists():
        require(verify(path.read_bytes(), size, token), "Cached file mismatch")
        return
    for attempt in range(4):
        try:
            with requests.get(source.URL + name, timeout=(10, 24), stream=True) as response:
                if response.status_code in (403, 429):
                    raise ValueError("Training source unavailable")
                response.raise_for_status()
                content = bytearray()
                for piece in response.iter_content(131072):
                    content.extend(piece)
                    require(len(content) <= size, "File exceeds published size")
                raw = bytes(content)
                require(verify(raw, size, token), "File failed digest check")
                store(path, raw)
                return
        except requests.RequestException:
            if attempt == 3:
                raise ValueError("Download interrupted. Rerun to resume.") from None
            sleep(2**attempt)


def batch(jobs, phase):
    unique = {j[0]: j for j in jobs}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i, _ in enumerate(pool.map(fetch, unique.values()), 1):
            if i % 20 == 0 or i == len(unique):
                print(phase, i, len(unique), flush=True)


def prepare(root, index, out):
    choices = inventory(root, index)
    batch([(out/"labels"/(r["oid"]+".txt"), r["label"], r["size"], r["oid"])
           for r in choices if r["size"]], "labels")
    for row in choices:
        raw = (out/"labels"/(row["oid"]+".txt")).read_bytes() if row["size"] else b""
        boxes = annotations(raw)
        require(bool(boxes) == bool(row["size"]), "Unexpected annotation")
        if len(boxes) < 2:
            yield dict(row, box=boxes[0] if boxes else None)


def area(box):
    return (box[2]-box[0]) * (box[3]-box[1])



def choose(items):
    positives = sorted((r for r in items if r["box"] and 0 < area(r["box"]) <= MAX_AREA),
                       key=lambda r: (area(r["box"]), r["digest"]))
    backgrounds = sorted((r for r in items if r["box"] is None), key=lambda r: r["digest"])
    size = min(CAP, len(positives), len(backgrounds))
    require(size > 0, "Need both classes")
    return positives[:size] + backgrounds[:size]


def retrieve(root, index, out):
    selected = choose(list(prepare(root, index, out)))
    plan = dict(revision=source.REV, source=source.INDEX, labels=LABELS, limit=MAX_AREA,
                selected=selected, training_only=True, acceptance=False, field_evidence=False)
    store(out/"plan.json", encode(plan))
    batch([(out/"frames"/(r["digest"]+".jpg"), r["image"], r["n"], r["digest"])
           for r in selected], "photos")
    return selected, sha(encode(plan))


def fingerprint(raw):
    from io import BytesIO
    from PIL import Image
    import cv2
    import numpy as np

    with Image.open(BytesIO(raw), formats=["JPEG"]) as img:
        w, h = img.size
        require(min(w, h) >= 128 and max(w, h) <= 8192 and w*h <= 24_000_000,
                "Bad image dimensions")
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(image is not None and image.shape[:2] == (h, w), "Cannot decode published frame")
    pixels = sha(encode([w, h])+image.tobytes())
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    thumb = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(thumb)[:8, :8].reshape(-1)[1:]
    bits = int.from_bytes(np.packbits(low > np.median(low)).tobytes(), "big")
    return pixels, bits, thumb


def is_duplicate(a, b):
    return a[0] == b[0] or ((a[1] ^ b[1]).bit_count() <= 8 and abs(a[2] - b[2]).mean() <= 5)


def distinct(candidates_with_signature):
    # Exclude both members of any ambiguous pair. Keep the smaller target first otherwise.
    conflicts = set()
    counts = Counter()
    for i, (r, sig) in enumerate(candidates_with_signature):
        for j, (s, other) in enumerate(candidates_with_signature[:i]):
            if bool(r["box"]) != bool(s["box"]) and is_duplicate(sig, other):
                conflicts.update([i, j])
    counts["ambiguous"] = len(conflicts)
    kept, seen = [], []
    for i, (r, sig) in enumerate(candidates_with_signature):
        if i in conflicts:
            continue
        if any(is_duplicate(sig, x) for x in seen):
            counts["repeated"] += 1
            continue
        seen.append(sig)
        kept.append(r)
    return sorted(kept, key=lambda x: x["digest"]), dict(counts)


def build(root, index, out):
    import cv2

    cv2.setNumThreads(1)
    selection, pin = retrieve(root, index, out)
    items = []
    for entry in selection:
        file = "frames/" + entry["digest"] + ".jpg"
        raw = (out/file).read_bytes()
        require(verify(raw, entry["n"], entry["digest"]), "Photo changed")
        sig = fingerprint(raw)
        row = dict(file=file, digest=entry["digest"], box=entry["box"], decoded=sig[0])
        items.append((row, sig))
    rows, excluded = distinct(items)
    positives = [r for r in rows if r["box"]]
    require(0 < len(positives) < len(rows), "No usable pairs")
    stats = dict(total=len(rows), marked=len(positives), blank=len(rows)-len(positives),
                 small=sum(area(r["box"]) <= .001 for r in positives))
    record = dict(plan=pin, revision=source.REV, license="CC BY 4.0", author="AlterMundi",
                  stats=stats, excluded=excluded, rows=rows, training_only=True,
                  field_evidence=False, acceptance=False, independent_incidents=None)
    store(out/"images.json", encode(record))
    print(stats, excluded, flush=True)
    return sha(encode(record))


if __name__ == "__main__":
    os.umask(0o077)
    original, metadata, target = map(Path, sys.argv[1:])
    print(build(original, metadata.read_bytes(), target))
