"""Bind original image identities to a separately sealed clock. No inference."""
from collections import Counter
from io import BytesIO
from pathlib import Path
import os

from PIL import Image
from scripts.fire_corpus import CREDIT, LICENSE
from scripts.fire_fresh_source import BASE, freeze, read, require, sha
from scripts.fire_unseen import PLAN, verify_plan


def previous(root):
    old = set()
    directories = ("样本库/frames", "外部烟羽/frames", "追加日期/frames",
                   "新增序列/hpwren/originals", "首分钟补标/extra/frames")
    for rel in directories:
        files = list((root / rel).rglob("*.jpg"))
        require(files, "Missing historical frame inventory")
        old.update(sha(f.read_bytes()) for f in files)
    viewed = {f.name.split("_")[-1] for f in (root / "样本库/frames").iterdir()}
    for rel in ("新增序列/hpwren", "首分钟补标/extra", "跟踪核验"):
        for row in read(root / rel / "inputs.json"):
            if row["group"][:8].isdigit():
                viewed.add(row["group"].split("_")[-1])
            old.add(row["digest"])
    training = read(root / "烟羽专用训练/history/train.json")
    require(all(row["digest"] in old for row in training), "Missing training frames")
    return old, viewed, {row["group"].split("_")[-1] for row in training}


def answer(digest, event, t):
    # No plume geometry was provided. -1 s is an ambiguous zero-adjacent
    # exposure, never a clear-background negative.
    kind = "pre_onset" if t < -1 else "omitted" if t < 0 else "missing_annotation"
    return dict(digest=digest, event=event, t=t, box_status=kind, boxes=[], box=None)


def bind(job, event, received, raw):
    key = sha((event["group"] + "/" + job["href"]).encode())
    digest = sha(raw)
    require(job["stamp"] - job["t"] == event["zero"], "Wrong clock")
    require(received == dict(key=key, digest=digest, bytes=len(raw)), "Exposure changed")
    with Image.open(BytesIO(raw)) as image:
        require(image.format == "JPEG" and 200000 <= image.width * image.height <= 16000000,
                "Unexpected source")
        image.load()
        size = list(image.size)
    group = event["group"]
    site = group.split("_")[-1].split("-")[0]
    entry = dict(group=group, site=site, stamp=job["stamp"], size=size,
                 digest=digest, file="frames/" + digest + ".jpg")
    return entry, answer(digest, group[:8], job["t"])


def seal(root, work, plan):
    verify_plan(work)
    require(plan == read(work / "truth/selection.json"), "Not the sealed selection")
    received = read(work / "truth/received.json")
    old, viewed, trained = previous(root)
    inputs, labels, links, groups = [], [], [], []
    used, dates = set(), set()
    (work / "frames").mkdir(exist_ok=True)
    for event in plan["selected"]:
        group = event["group"]
        view, date = group.split("_")[-1], group[:8]
        require(date not in dates, "Repeated date")
        dates.add(date)
        geometry = None
        for job in event["frames"]:
            name = group + "/" + job["href"]
            source = work / "raw" / (sha(name.encode()) + ".jpg")
            entry, label = bind(job, event, received[len(inputs)], source.read_bytes())
            digest = entry["digest"]
            require(digest not in old and digest not in used, "Duplicate exposure")
            require(geometry is None or entry["size"] == geometry, "Resolution changed")
            geometry = entry["size"]
            used.add(digest)
            dest = work / entry["file"]
            if not dest.exists():
                os.link(source, dest)
            require(sha(dest.read_bytes()) == digest, "Published frame changed")
            inputs.append(entry)
            labels.append(label)
            links.append(dict(digest=digest, source=BASE + name))
        groups.append(dict(group=group, zero=event["zero"], daytime=event["daytime"],
                           wall_time=event["wall_time"], aliases=event["aliases"],
                           french_day_overlap=event["french_day_overlap"],
                           satellite_day_overlap=event["satellite_day_overlap"],
                           strict=not (event["french_day_overlap"] or event["satellite_day_overlap"]),
                           view_seen_project=view in viewed, view_seen_training=view in trained))
    require(len(received) == len(inputs) and len(inputs) == len(dates) * 26,
            "Mismatched frame count")
    require(inputs == sorted(inputs, key=lambda r: (r["group"], r["stamp"])),
            "Input order changed")
    parts = {"truth/labels.json": labels, "truth/groups.json": groups,
             "truth/links.json": links, "inputs.json": inputs}
    for path, data in parts.items():
        freeze(work / path, data)
    freeze(work / "lock.json", dict(
        files={k: sha((work / k).read_bytes()) for k in (*parts, "truth/received.json")},
        selection=PLAN, dates=len(dates), count=len(inputs),
        sizes=Counter("x".join(map(str, r["size"])) for r in inputs),
        previous_digests=len(old), credit=CREDIT, license=LICENSE,
        time_source="https://www.hpwren.ucsd.edu/FIgLib/", geometry_labels=0))
