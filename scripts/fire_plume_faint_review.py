"""Build a private offline timeline from archived, hash-checked original photographs."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import quote

from scripts import fire_plume_faint_persist as replay
from scripts.fire_feature_maps import store
from scripts.fire_refine_data import checked, read, require
from scripts.fire_refine_metrics import _located

FROZEN = "a4b2d8f21aebb25a80c956393c41354d3447d2b9a4eaf820602b2b9a43fa372e"
METHODS = ("current", "photo", "faint", "faint_center", "persistent")
CAMERAS = {"bm": "大黑山", "lp": "莱昂斯峰", "om": "奥泰山"}
DIRECTION = {"n": "北", "w": "西", "s": "南", "e": "东"}


def verdict(prompt, truth, time):
    if not prompt["on"]:
        return "未提示"
    if not prompt["box"]:
        return "提示无位置"
    if time < 0:
        return "参考时刻前提示"
    if not truth:
        return "无位置标注"
    return "位置吻合" if _located(prompt["box"], truth) else "位置偏离"


def title(group):
    date = group[:8]
    site, direction, kind, *_ = group.split("_")[-1].split("-")
    device = "IQeye" if kind == "iqeye" else "Mobotix"
    return f"{date[:4]}-{date[4:6]}-{date[6:]}　{CAMERAS[site]} · {DIRECTION[direction]}向 · {device}"


def picture(root, output, label):
    base = (root / "样本库").resolve()
    path = (base / label["file"]).resolve()
    require(path.is_relative_to(base) and path.is_relative_to(root.resolve()))
    require(checked(path, label["digest"])[:2] == b"\xff\xd8")
    return quote(os.path.relpath(path, output))


def build(root, output):
    require(output.resolve().is_relative_to(root.resolve()))
    report = read(output, "persistent", FROZEN)
    sky = read(output, "sky-summary", report["sky"])
    base = read(output, "evaluation", replay.horizon.EVALUATION)
    labels = replay.horizon.scoring.trial.model.teacher.source(root)["timeline"]
    traces = {t["id"]: t for t in sky["traces"]["timeline"]}
    restored = {item["id"] for item in report["changes"]["timeline"]}
    groups = defaultdict(list)
    for i, (r, s, b, label) in enumerate(zip(report["frames"], sky["frames"],
                                             base["first"]["frames"], labels, strict=True)):
        require(r["id"] == s["id"] == b["id"] == i)
        require(r["digest"] == label["digest"] == s["digest"] == b["digest"])
        require(r["group"] == label["group"] and r["t"] == label["t"])
        prompts = {**b["prompts"], **s["prompts"], **r["prompts"]}
        states = [verdict(prompts[m], r["boxes"], r["t"]) for m in METHODS]
        offset = traces[i]["offset"] if i in traces else None
        levels = None
        if offset is not None:
            trace = traces[i]
            directory = output / "sky" / trace["watch"]
            curve = read(directory, "curve", (directory / "complete").read_text())
            require(curve["protocol"] == sky["policy"] and curve["digest"] == trace["watch"])
            levels = curve["levels"]
            require(replay.horizon.sky.nearby(trace["box"], levels) == offset)
        items = groups[r["group"]]
        require(not items or items[-1]["time"] < r["t"])
        items.append(dict(
            time=r["t"], lag=r["lag"], path=picture(root, output, label),
            truth=r["boxes"][0] if r["boxes"] else None,
            boxes=[prompts[m]["box"] for m in METHODS], states=states, sky=levels,
            recovered=i in restored, digest=r["digest"],
        ))
    require(len(groups) == 22 and sum(map(len, groups.values())) == 1105)
    payload = [dict(name=title(g), frames=items) for g, items in groups.items()]
    require(len({r["name"] for r in payload}) == len(payload))
    template = Path(__file__).with_suffix(".html").read_text()
    encoded = json.dumps(payload, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    require(template.count("/*ARCHIVE*/") == 1)
    content = template.replace("/*ARCHIVE*/", encoded).encode()
    store(output / "首烟时间与位置.html", content)
    return sha256(content).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print("review", build(args.root, args.output))
