"""Build a local reader of frozen onset predictions. No inference or live dispatch."""
import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_onset import read, require, serialize
from scripts.fire_plume_inputs import file_sha
from scripts.fire_rise_joint import judge

PIN = "d7138cde39918ec160b95273f9e19595c2e8ddd98cc4667408245f15c8feda53"
ZONE = ZoneInfo("America/Los_Angeles")


def box(value):
    if not value:
        return None
    require(isinstance(value, (list, tuple)) and len(value) == 4
            and 0 <= value[0] < value[2] <= 1 and 0 <= value[1] < value[3] <= 1,
            "Invalid image overlay")
    return value


def build(root):
    root = Path(root).resolve()
    base, study = root / "独立首烟", root / "首烟动态定位"
    frozen = [study / "unseen" / name for name in ("scores.json", "agreement.json")]
    require(all(f.is_file() for f in frozen), "Complete scoring before viewing")
    before = [file_sha(p) for p in frozen]
    lock = read(base / "lock.json", PIN)
    images = read(base / "inputs.json", lock["files"]["inputs.json"])
    groups = read(base / "truth/groups.json", lock["files"]["truth/groups.json"])
    labels = read(base / "truth/labels.json", lock["files"]["truth/labels.json"])
    rows, report = judge(root, study, "unseen", PIN)
    require(before == [file_sha(p) for p in frozen], "Scores changed")
    require(len(rows) == lock["count"] == 286 and len(groups) == lock["dates"] == 11,
            "Incomplete archive")
    clocks = {g["group"]: g["zero"] for g in groups}
    sequence, seen = defaultdict(list), set()
    for frame, label, result in zip(images, labels, rows, strict=True):
        key, group = frame["digest"], frame["group"]
        dt = frame["stamp"] - clocks[group]
        src = base / frame["file"]
        require(key not in seen and key == result["key"] == label["digest"]
                and dt == result["seconds"] == label["t"] and frame["stamp"] == result["stamp"]
                and group == result["group"] and frame["file"] == "frames/" + key + ".jpg"
                and src.resolve().is_relative_to(base.resolve()) and file_sha(src) == key,
                "Frame identity or time mismatch")
        seen.add(key)
        old, new = bool(result["original"]), bool(result["joint"])
        require(not old or new, "Original prompt dropped")
        region = result["dual"] if old else result["joint"] if new else None
        sequence[group].append(dict(
            src=quote(str(src.relative_to(root))), size=frame["size"], dt=dt,
            time=datetime.fromtimestamp(frame["stamp"], ZONE).strftime("%H:%M:%S"),
            old=old, new=new, alarm=bool(result["alarm"]), region=box(region),
            motion=box(result["rise"]), refined=box(result["boundary"]),
            excluded=label["box_status"] == "omitted"))
    days = []
    for group, frames in sequence.items():
        require(len(frames) == 26 and all(a["dt"] < b["dt"] for a, b in zip(frames, frames[1:])),
                "Bad frame order")
        zero = datetime.fromtimestamp(clocks[group], ZONE)
        camera = group.split("_")[-1].split("-")
        facing = {"n": "北", "s": "南", "w": "西", "e": "东"}[camera[1]]
        first = {method: next((f["dt"] for f in frames if f[method] and 0 <= f["dt"] <= 300), None)
                 for method in ("old", "new")}
        added = first["old"] is None and first["new"] is not None and first["new"] <= 60
        rank = 0 if added else 1 if first["new"] is None else 2 if first["new"] > 60 else 3
        start = first["new"] if first["new"] is not None else next(f["dt"] for f in frames if f["dt"] >= 0)
        days.append(dict(date=zero.strftime("%Y-%m-%d"), zero=zero.strftime("%H:%M:%S"),
                         camera=f"{camera[0].upper()} 站 · 朝{facing}", frames=frames, first=first,
                         rank=rank, initial=next(i for i, f in enumerate(frames) if f["dt"] == start)))
    for code, key in (("old", "original"), ("new", "joint")):
        stats = report["all"][key]
        hits = [d["first"][code] for d in days if d["first"][code] is not None]
        require(stats["dates"] == len(days) and stats["first_five"] == len(hits)
                and stats["first_minute"] == sum(t <= 60 for t in hits), "Report mismatch")
    return dict(days=sorted(days, key=lambda d: (d["rank"], d["date"])),
                old=report["all"]["original"], new=report["all"]["joint"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root
    payload = serialize(build(root)).decode().replace("<", r"\u003c")
    page = Path(__file__).with_suffix(".html").read_text()
    require(page.count("/*SEALED*/") == 1, "Template mismatch")
    (root / "独立首烟复核.html").write_text(page.replace("/*SEALED*/", payload))
