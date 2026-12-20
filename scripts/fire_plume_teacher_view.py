"""Build a self-contained comparison of already-open development images. Keep the output private."""

import argparse
import base64
import json
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from scripts import fire_plume_teacher_replay as run
from scripts.fire_plume_recover import PREDICTIONS
from scripts.fire_refine_data import checked, read, require
from scripts.fire_site_report import source

EVALUATION = "e953753e05f814c744494b284ab04a5d0abab25b6e13945420abdf61a58aefa1"


def previous(labels, i):
    require(0 < i < len(labels))
    a, b = labels[i - 1], labels[i]
    require(all(a[k] == b[k] for k in ("site", "event", "group", "size")))
    gap = b["stamp"] - a["stamp"]
    require(0 < gap <= 150 and a["digest"] != b["digest"])
    return gap


def picture(base, row):
    path = (base / row["file"]).resolve()
    require(path.is_relative_to(base))
    raw = checked(path, row["digest"])
    require(raw[:2] == bytes([255, 216]))
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def render(pictures, items):
    template = Path(__file__).with_suffix(".html").read_text()

    def encode(data):
        return json.dumps(data, separators=(",", ":"), allow_nan=False).replace(
            "<", "\\u003c"
        )

    return template.replace("/*IMAGES*/", encode(pictures)).replace(
        "/*LIST*/", encode(items)
    )


def build(args, output):
    report = read(output, "evaluation", EVALUATION)
    require(not report["acceptance"] and not report["field_evidence"])
    groups = run.verify(output, report["models"], report["replay"])
    groups["quality"] = read(args[-1] / "replay", "index", PREDICTIONS)
    labels = source(args[0])["timeline"]
    cases = report["cases"]
    selected = {c["id"] for c in cases}
    require(
        len(selected) == len(cases) == 25 and len({s["event"] for s in cases}) == 14
    )
    items = []
    for c in cases:
        i = c["id"]
        gap = previous(labels, i)
        b = labels[i]
        require(
            b["event"] == c["event"] and b["box_status"] == "annotated" and b["box"]
        )
        items.append(
            dict(
                id=i,
                gap=gap,
                box=b["box"],
                event=b["event"],
                lag=c["lag"],
                original_size=c["original_size"],
                allowed=c["allowed"],
                ready=c["ready"],
                size=b["size"],
                views=[],
            )
        )
    for name in ("quality", *run.teacher.ARMS):
        out = args[-1] if name == "quality" else output / name
        results = run.replay.predictions([*args[:-1], out], "timeline", groups[name])
        predictions = {i: v for i, v in enumerate(results) if i in selected}
        for item, c in zip(items, cases, strict=True):
            i = item["id"]
            src, entry = predictions[i]
            point = entry["predictions"]["quality"][0]
            details = c["methods"][name]
            require(
                src["digest"] == labels[i]["digest"]
                and point["score"] == details["score"]
            )
            item["views"].append(
                dict(
                    box=compact(point["box"]),
                    score=point["score"],
                    iou=details["first"],
                    displayed=details["shown"],
                    peak=details["peak"],
                    threshold=report["cutoffs"][name],
                )
            )
    base = (args[0] / "样本库").resolve()
    pictures = {
        i: picture(base, labels[i])
        for i in sorted(selected | {i - 1 for i in selected})
    }
    return render(pictures, items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    run.replay.data.paths(parser)
    parser.add_argument("result", type=Path)
    *args, output = vars(parser.parse_args()).values()
    html = build(args, output)
    file = output / "首分钟画面对照.html"
    with file.open("x", encoding="utf-8") as stream:
        stream.write(html)
    print(file.name, file.stat().st_size)
