"""Read-only local operator comparison. Input references only, no incidents or submissions."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_feature_maps import checked, store
from scripts.fire_site_report import assemble, datasets, earliest, match, require, run, source

OPTIONS = dict(
    current="现用方案", history="连续画面", rank="同位置对照", agreement="两种判断一致", single="单帧对照"
)


def station(group):
    site, direction, *_ = group.rsplit("_", 1)[-1].split("-")
    name = {"bm": "Big Black Mountain", "om": "Otay Mountain", "lp": "Lyons Peak", "bh": "Boucher Hill"}
    return name[site] + " · " + {"e": "东向", "s": "南向", "w": "西向", "n": "北向"}[direction[0]]


def photo(root, dest, folder, item):
    path = (folder / (item["digest"] + ".watch.jpg")).resolve()
    require(path.is_relative_to(root.resolve()))
    checked(path, item["watch"])
    return quote(os.path.relpath(path, dest))


def choices(row, fixed, boxes):
    output = {}
    for key in OPTIONS:
        signal = row["current"] if key == "current" else row[key]["total"]
        if row["alarm"]:
            state = "已报警"
        elif row["follow"]:
            state = "已提示复查"
        else:
            state = "未报警"
        if row["current"]:
            msg = "现用方案标记"
        elif signal:
            msg = "补充位置"
        elif key != "current" and not row[key]["ready"]:
            msg = "缺少可用的历史画面"
        elif fixed:
            msg = "本方案无新增位置"
        else:
            msg = "未标出位置"
        kind = fixed or ("hit" if match(signal, boxes) else "offset" if signal else "miss")
        output[key] = dict(signal=signal, kind=kind, caption=f"现用方案{state} · {msg}")
    return output


def export(root, encoded, dest, previous, pin):
    summary = json.loads(checked(dest / "outcomes.json", pin))
    forecast, current = summary["forecast"], summary["extra"]
    require(run(root, encoded, dest, previous, forecast, current) == pin)
    decisions = assemble(root, encoded, dest, previous, forecast, current)
    data = datasets(root, encoded)
    labels = source(root)["timeline"]
    origin = earliest(labels)
    cards = []
    for name in ("timeline", "days"):
        folder, rows = data[name]
        last = {}
        for i in sorted(range(len(rows)), key=lambda i: rows[i]["stamp"]):
            item, row = rows[i], decisions[name][i]
            camera, stamp = item["group"], item["stamp"]
            old = last.get(camera)
            last[camera] = item
            boxes, offset, fixed = [], None, None
            if name == "timeline":
                label = labels[i]
                offset = label["t"]
                if label["box_status"] == "annotated" and label["box"] and 0 <= offset <= 60:
                    boxes = [label["box"]]
                elif not label["box"] and stamp <= origin[label["event"]] - 300:
                    fixed = "before"
                else:
                    continue
            else:
                fixed = "control"
            views = choices(row, fixed, boxes)
            if fixed and not any(row[key]["extra"] for key in OPTIONS if key != "current"):
                continue
            gap = stamp - old["stamp"] if old else 0
            paired = old and old["size"] == item["size"] and 0 < gap <= 150
            date = datetime.fromtimestamp(stamp, ZoneInfo("America/Los_Angeles"))
            focus = next((v["signal"] for v in views.values() if v["signal"]), None)
            cards.append(
                dict(
                    view=station(camera),
                    date=date.strftime("%Y-%m-%d %H:%M:%S"),
                    offset=offset,
                    lag=gap if paired else None,
                    boxes=boxes,
                    choices=views,
                    current=photo(root, dest, folder, item),
                    focus=focus,
                    past=photo(root, dest, folder, old) if paired else None,
                )
            )
    expected = summary["results"]["timeline"]
    require(sum(bool(r["boxes"]) for r in cards) == expected["inclusive"]["n"])
    for key in OPTIONS:

        def count(kind):
            return sum(
                row["choices"][key]["kind"] == kind and bool(row["choices"][key]["signal"]) for row in cards
            )

        report = expected["inclusive"][key]
        require(count("hit") == (report if key == "current" else report["total"])["correct"])
        if key != "current":
            require(count("control") == summary["results"]["days"][key]["added"])
            require(count("before") == expected["earlier"][key]["added"])
    template = Path(__file__).with_name("fire_plume_review.html").read_text()
    template = template.replace("首分钟烟羽复查", "首分钟烟羽识别对照").replace("档案零点", "档案首烟")
    template = template.replace("打开原图", "打开值守图")
    template = template.replace("HPWREN 历史影像", "HPWREN 历史回放")
    require(template.count("__FROZEN_CASES__") == 1)
    content = dict(
        rows=cards,
        totals=dict(before=expected["earlier"]["n"], control=summary["results"]["days"]["n"]),
        options=[dict(key=k, name=v) for k, v in OPTIONS.items()],
    )
    data = json.dumps(content, allow_nan=False, ensure_ascii=False).replace("<", r"\u003c")
    return store(dest / "首分钟烟羽识别对照.html", template.replace("__FROZEN_CASES__", data).encode())


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "dest", "previous"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    print(export(args.root.resolve(), args.encoded, args.dest, args.previous, args.summary))
