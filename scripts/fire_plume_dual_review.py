"""Location-by-location replay for the two-scale comparison, local historical data only."""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from scripts import fire_plume_dual_score as scoring, fire_sage, fire_sage_control as control
from scripts import fire_sage_control_view as view, fire_sage_watch as watch
from scripts.fire_blind_infer import freeze
from scripts.fire_joint_archive import CAMERAS, camera, read, require
from scripts.fire_sage_score import contains_center


def breakdown(row, chosen, truth):
    if chosen["original"]:
        return "原时序已提示"
    if not row["previous"]:
        return "缺少相邻照片"
    if not row["tiles"]:
        return "烟雾模型无提示"
    if not contains_center([fire_sage.box(i) for i in row["tiles"]], truth):
        return "提示格未覆盖标注中心"
    if not any(c["near"] and c["near"][0] >= .5 for c in row["scores"].values()):
        return "近景未达提示线"
    if not chosen["all-both"]:
        return "两种尺度未同时通过"
    return "保留补查" if chosen["new-both"] else "被上次提示过滤"


def sources(root, joint):
    photos = {}
    for folder, item, _ in scoring.extended.history.plan(root):
        photos[item["digest"]] = folder / item["file"]
    _, pairs = fire_sage.evaluate_inputs(control.inputs(root, "france50"), "france50")
    for now, prev in pairs:
        for item in (now, prev):
            if item:
                photos[item["digest"]] = root / "追加日期" / item["file"]
    for group in CAMERAS:
        seq = camera(joint / "archive" / group)
        for key, name in zip(seq.hashes, seq.files, strict=True):
            photos[key] = seq.folder / name
    for folder, item, _ in watch.inputs(root):
        photos[item["digest"]] = folder / item["file"]
    return photos


def build(root, joint, old, archive, output):
    require(output.resolve().is_relative_to(root.resolve()), "Review must be private")
    report = scoring.evaluate(root, joint, old, archive, output)
    selected = json.loads(read(output / "selected.json", limit=10000000, pin=report["predictions"]))
    frames = json.loads(read(output / "complete.json", limit=10000000, pin=selected["inputs"]))["frames"]
    labels = scoring.references.labels(root)
    photos = sources(root, joint)
    cameras = {v["group"]:v for c in json.loads(read(joint / "review.json", pin=view.REVIEW))["cases"]
               for v in c["cameras"]}
    groups = defaultdict(list)
    causes = Counter()

    def photo(key):
        path = photos[key]
        require(path.resolve().is_relative_to(root.resolve()), "Unknown image directory")
        read(path, limit=16000000, pin=key)
        return quote(os.path.relpath(path, output))

    for row, choice in zip(frames, selected["decisions"], strict=True):
        src, g, t = row["source"], row["group"], row["at"]
        require(row["key"] == choice["key"], "Changed source order")
        picks = choice["results"]
        added = not picks["original"] and any(picks.values())
        truth, offset = None, None
        if src == "joint":
            if not added:
                continue
            offset = t - CAMERAS[g][0]
            group = "火场补查"
        elif src == "day":
            if not added:
                continue
            group = "连续两天新增"
        else:
            _, offset, status, rect = labels[src, g, t]
            truth = rect if status == "annotated" else None
            if src == "france50":
                group = "法国同帧"
            elif status == "pre_onset" and any(picks.values()):
                group = "起烟前提示"
            elif truth and 0 <= offset <= 60:
                group = "首分钟"
                causes[breakdown(row, picks, truth)] += 1
            elif truth and added:
                group = "后续补查"
            else:
                continue
        name = "Boucher Hill 西向" if src == "day" else view.title_for(src, g, cameras)
        boxes = {arm:fire_sage.box(p["tile"]) for arm,p in picks.items() if p and p["tile"] is not None}
        old_frame = row["previous"]
        groups[group].append(dict(camera=name, at=t, offset=offset, current=photo(row["key"]),
            previous=photo(old_frame[1]) if old_frame else None, prev_at=old_frame[0] if old_frame else None,
            truth=truth, boxes=boxes, arms=picks, french=src=="france50",
            reason=breakdown(row, picks, truth) if group=="首分钟" else None))
    require(len(groups["首分钟"]) == 34 and len(groups["法国同帧"]) == 37, "Missing cases")
    for items in groups.values():
        items.sort(key=lambda a:(a["at"],a["camera"]))
    freeze(output / "first-review.json", dict(reasons=causes, groups={k:len(v) for k,v in groups.items()},
                                              predictions=report["predictions"]))
    payload = json.dumps(groups, ensure_ascii=False, separators=(",",":"), allow_nan=False).replace("<","\\u003c")
    return Path(__file__).with_suffix(".html").read_text(encoding="utf-8").replace("__CROPS__",payload)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "joint", "old", "archive", "output"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    page = build(**vars(args))
    with NamedTemporaryFile(dir=args.output, delete=False) as file:
        file.write(page.encode())
    os.replace(file.name, args.output / "首分钟位置复核.html")
