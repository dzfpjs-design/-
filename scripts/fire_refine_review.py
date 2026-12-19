"""Compare a localized plume to earlier cues from this same archived camera and event."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.fire_refine_evidence import evidence
from scripts.fire_feature_maps import store, checked
from scripts.fire_refine_assess import METHODS, SUPPLEMENTS, run, report, require
from scripts.fire_refine_metrics import _located, evaluate
from scripts.fire_site_review import photo, station

LABELS = {
    "current": "现用方案",
    "monitor_joint": "值守图 · 重新筛选",
    "history": "连续画面 · 原位置",
    "monitor_fixed": "值守图 · 修正范围",
    "monitor_order": "值守图 · 修正并重排",
    "native_fixed": "原尺寸 · 修正范围",
    "native_order": "原尺寸 · 修正并重排",
    "native_joint": "原尺寸 · 重新筛选",
    "monitor_fill": "值守图 · 只补空缺",
    "native_fill": "原尺寸 · 只补空缺",
}
ZONE = ZoneInfo("America/Los_Angeles")


def explain(row, key, kind, previous):
    signal = row["current"] if key == "current" else row[key]["total"]
    if key in SUPPLEMENTS and row["history"]["extra"]:
        status = "保留原时序提示"
    elif row["alarm"]:
        status = "原有报警"
    elif row["follow"]:
        status = "原有复查"
    elif row["current"]:
        status = "原有提示"
    elif signal:
        status = "新增提示"
    elif key != "current" and not row[key]["ready"]:
        status = "前后画面无法比对"
    else:
        status = "无位置提示"
    return dict(
        signal=signal,
        caption=status,
        trail=previous,
        kind=kind
        or (
            "hit" if _located(signal, row["boxes"]) else "offset" if signal else "miss"
        ),
    )


def cards(root, out, groups, records):
    output = []
    for split in ("timeline", "days"):
        folder, items = groups[split]
        past = {}
        trails = defaultdict(list)
        for i in sorted(range(len(items)), key=lambda i: items[i]["stamp"]):
            item = items[i]
            row = records[split][i]
            stamp = item["stamp"]
            camera = item["group"]
            key = (row.get("event"), camera)
            old = past.get(key)
            past[key] = item
            fixed = "control" if split == "days" else "before"
            main = split == "timeline" and row["boxes"] and 0 <= row["lag"] <= 60
            proxy = split == "days" or row["before"]
            include = main or (proxy and any(row[m]["extra"] for m in METHODS))
            if not include and (split == "days" or row["lag"] >= 0):
                continue
            date = datetime.fromtimestamp(stamp, ZONE)
            current = photo(root, out, folder, item) if include else None
            variants = {}
            for method in LABELS:
                positions = trails[(key, method)]
                if include:
                    variants[method] = explain(
                        row,
                        method,
                        None if main else fixed,
                        positions[::-1] if main else [],
                    )
                if split == "timeline" and row["lag"] < 0:
                    box = (
                        row["current"] if method == "current" else row[method]["total"]
                    )
                    if box:
                        current = current or photo(root, out, folder, item)
                        positions.append(
                            dict(time=date.strftime("%H:%M:%S"), photo=current, box=box)
                        )
            if include:
                gap = stamp - old["stamp"] if old else 0
                paired = old and old["size"] == item["size"] and 0 < gap <= 150
                output.append(
                    dict(
                        view=station(camera),
                        date=date.strftime("%Y-%m-%d %H:%M:%S"),
                        offset=row.get("lag"),
                        lag=gap if paired else None,
                        boxes=row["boxes"] if main else [],
                        choices=variants,
                        current=current,
                        focus=next(
                            (v["signal"] for v in variants.values() if v["signal"]),
                            None,
                        ),
                        past=photo(root, out, folder, old) if paired else None,
                    )
                )
    return sorted(
        output,
        key=lambda r: (not r["boxes"], r["offset"] if r["offset"] is not None else 1e9),
    )


def publish(root, encoded, prior, previous, archive, out, pin):
    results = json.loads(checked(out / "results.json", pin))
    digest, records = run(
        root, encoded, prior, previous, archive, out, results["mps"], results["cpu"]
    )
    require(pin == digest)
    stats = evaluate(records, METHODS + SUPPLEMENTS)
    groups = report.datasets(root, encoded)
    rows = cards(root, out, groups, records)
    media = evidence(root, out, groups, rows)
    require(sum(bool(r["boxes"]) for r in rows) == stats["inclusive"]["annotated"])
    for method in LABELS:
        views = [r["choices"][method] for r in rows]
        require(
            sum(v["kind"] == "hit" for v in views)
            == stats["inclusive"]["methods"][method]["located"]
        )
        if method != "current":
            for slot, kind in [("before", "before"), ("days", "control")]:
                # Existing boxes may also occur on frames that another method added.
                require(
                    sum(
                        v["kind"] == kind
                        and v["caption"] in ("新增提示", "保留原时序提示")
                        for v in views
                    )
                    == stats[slot]["methods"][method]["added"]
                )
    spec = dict(
        media=media,
        rows=rows,
        recheck=True,
        totals=dict(before=stats["before"]["frames"], control=stats["days"]["frames"]),
        options=[dict(key=k, name=v) for k, v in LABELS.items()],
    )
    text = json.dumps(spec, allow_nan=False, ensure_ascii=False).replace("<", r"\u003c")
    template = Path(__file__).with_name("fire_plume_review.html").read_text()
    template = (
        template.replace("首分钟烟羽复查", "烟羽位置核对")
        .replace("档案零点", "参考时刻")
        .replace("打开原图", "打开值守图")
        .replace("HPWREN 历史影像", "HPWREN 历史回放")
    )
    require(template.count("__FROZEN_CASES__") == 1)
    return store(
        out / "烟羽位置核对.html", template.replace("__FROZEN_CASES__", text).encode()
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "encoded", "prior", "previous", "archive", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--pin", required=True)
    print(publish(**vars(parser.parse_args())))
