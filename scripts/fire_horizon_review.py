"""Read-only, local case comparison of gains and regressions in the opened replay."""

import argparse
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
from urllib.parse import quote

from scripts import fire_horizon_follow as follow
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, encode
from scripts.fire_blind_server import publish

assess = follow.assess
SCORE = "722bd27e4fc5fcd525d194e8ce66cce891f2e52cf125aaa0dffc4cc73bccc2bf"
NOTES = {
    "expired": "下一张超出 60 秒",
    "not_repeated": "下一张未再次出现",
    "not_comparable": "视野或画面不可比",
    "no_localization": "定位依据不足",
    "outside_motion_range": "位置变化不符合复看条件",
    "supported": "同一位置再次出现",
}


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def verdict(box, truth):
    if not box:
        return "未提示"
    if truth is None:
        return "有提示"
    if not truth:
        return "误报"
    hit = assess.matches(box, truth)
    return "位置吻合" if hit["iou50"] else "覆盖中心" if hit["covered"] else "位置偏离"


def build(root, previous, older, folder, output):
    check(
        not output.exists()
        and not output.is_symlink()
        and output.resolve().is_relative_to(root)
    )
    metadata = json.loads(read(folder / "复看评估.json", SCORE))
    replay = json.loads(read(folder / "复看记录.json", metadata["source"]))
    check(
        replay["inputs"] == follow.FOUR
        and not replay["field_evidence"]
        and not replay["acceptance"]
    )
    methods = follow.arms(folder)
    sources = assess.replay.inputs(root, previous)
    paths = {
        k: root / v
        for name in ("reset", "france", "watch", "clear")
        for k, v in sources[name].items()
    }
    current = json.loads(
        read(older / "同日起点复测/原模型/baseline.json", assess.BASELINE)
    )["rows"]
    truth = {key: b for key, _, b in assess.france.references(root)}
    start = {}
    titles = {}
    labels = assess.compare.history_labels(root)
    reset = previous / "切换视野"
    review = json.loads(read(reset / "restart.json", assess.REVIEW))
    index = json.loads(read(reset / "index.json", review["index"]))
    for view, rows in replay["rows"].items():
        packets = json.loads((reset / (view + ".json")).read_bytes())["rows"]
        check(assess.digest(packets) == index["views"][view])
        for row, old in zip(rows, packets, strict=True):
            k = row["key"]
            verdict_name, boxes, identity = labels[view]["frames"][row["stamp"]]
            check(k == old["sha256"] == identity and row["stamp"] == old["epoch"])
            current[k] = old["temporal"]["box"]
            truth[k] = None if verdict_name == "unknown" else boxes
            start[k] = row["stamp"] - rows[0]["stamp"]
            titles[k] = stamp(row["stamp"])

    def picture(key, mode="compare", repeat=None):
        path = paths[key].resolve()
        check(path.is_relative_to(root))
        read(path, key)
        marks = truth.get(key)
        if mode == "compare":
            boxes = [
                current[key] or methods[k][key]["strict"]
                for k in ("old_background", "new_limit")
            ]
        else:
            boxes = [follow.leading(methods["new_background"][key]), repeat]
        check(all(box is None or assess.compare.valid(box) for box in boxes))
        return dict(
            url=quote(os.path.relpath(path, output.parent)),
            truth=marks,
            title=titles.get(key, "Pyro-SDIS"),
            boxes=boxes,
            states=[verdict(b, marks) for b in boxes],
        )

    lost = []
    avoided = []
    remaining = []
    change = []
    second = []
    for rows in replay["rows"].values():
        accepted = []
        for i, row in enumerate(rows):
            k = row["key"]
            if truth[k]:
                accepted.append((k, picture(k)))
            if row["requested"]:
                frames = [picture(k, "repeat")]
                reason = "窗口内没有下一张画面"
                if i + 1 < len(rows):
                    other = rows[i + 1]
                    check(other["earlier"] == k)
                    frames.append(picture(other["key"], "repeat", other["box"]))
                    reason = NOTES[other["disposition"]]
                second.append(dict(title=reason, pictures=frames))
        earlier = [(k, p) for k, p in accepted if p["states"][0] == "位置吻合"]
        if earlier and all(p["states"][1] != "位置吻合" for _, p in accepted):
            k, p = earlier[0]
            lost.append(dict(title=f"首次标注后 {start[k]} 秒", pictures=[p]))
    for k in sorted(current.keys() & sources["france"].keys()):
        if truth[k] is None or current[k]:
            continue
        a, b = [methods[m][k]["strict"] for m in ("old_background", "new_limit")]
        if truth[k] == []:
            if a and not b:
                avoided.append(dict(title="不再误报", pictures=[picture(k)]))
            if b:
                remaining.append(dict(title="仍有误报", pictures=[picture(k)]))
        elif (
            assess.matches(a, truth[k])["iou50"] != assess.matches(b, truth[k])["iou50"]
        ):
            gain = assess.matches(b, truth[k])["iou50"]
            change.append(
                dict(
                    title="重训后找准" if gain else "重训后未找准",
                    pictures=[picture(k)],
                )
            )
    change.sort(key=lambda v: v["title"] != "重训后找准")
    day = []
    for i, row in enumerate(replay["days"]):
        if row["reason"] != "repeat":
            continue
        prev = replay["days"][i - 1]
        check(prev["key"] == row["earlier"])
        for f in (prev, row):
            titles[f["key"]] = stamp(f["stamp"])
        extra = any(s["start"] <= row["stamp"] <= s["end"] for s in metadata["added"])
        day.append(
            dict(
                title="新增复核时段" if extra else "原有复核时段",
                pictures=[
                    picture(prev["key"], "repeat"),
                    picture(row["key"], "repeat", row["box"]),
                ],
            )
        )
    groups = [lost, avoided, remaining, change, second, day]
    check(list(map(len, groups)) == [3, 7, 2, 27, 16, 3])
    return groups


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "previous", "older", "folder", "output"):
        cli.add_argument(name, type=Path)
    opt = cli.parse_args()
    content = build(**vars(opt))
    template = Path(__file__).with_suffix(".html").read_text()
    check(template.count("<!--DATA-->") == 1)
    publish(
        opt.output,
        template.replace(
            "<!--DATA-->", escape(encode(content).decode(), quote=False)
        ).encode(),
    )
    print([len(g) for g in content])
