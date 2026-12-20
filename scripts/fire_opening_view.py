"""Build a private, read-only first-minute comparison with no network or field write path."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import quote

from scripts import fire_opening_score as score
from scripts.fire_blind_infer import check
from scripts.fire_blind_server import private_folder
from scripts.fire_opening_burden import measure
from scripts import fire_projectx_clock as clock


def category(old, new):
    if new is None:
        return "miss"
    if old is None:
        return "gain"
    return "early" if new < old else "same"


def render(folder, archive, burden, remaining):
    views, clips, doc = score.build(folder, archive)
    arms = [
        "temporal",
        "assisted",
        "plus-full",
        "raccoon",
        "yolo11n",
        "smokeynet",
        "both-scales",
    ]

    def url(path):
        check(path.is_file() and not path.is_symlink())
        return quote(str(path.resolve().relative_to(folder.resolve())), safe="/")

    def point(frame):
        boxes = []
        for arm in arms:
            decision = frame["decisions"][arm]
            boxes.append(None if decision is None else (decision["box"] or []))
        return dict(src=url(frame["path"]), boxes=boxes, marks=frame.get("marks", []))

    france = []
    for view in views:
        metrics = doc["france"]["by_view"][view["key"]]
        old, new = (metrics[k]["precise"] for k in arms[:2])
        rows = []
        for p in view["points"]:
            stamp = (
                datetime.fromtimestamp(p["stamp"], timezone.utc)
                .isoformat(timespec="seconds")
                .split("+")[0]
            )
            rows.append(dict(**point(p), offset=p["offset"], stamp=stamp))
        france.append(
            dict(
                rows=rows,
                focus=next(i for i, r in enumerate(rows) if r["offset"] == (new or 0)),
                old=old,
                new=new,
                group=category(old, new),
                separate=view["key"] in remaining,
            )
        )
    france.sort(key=lambda v: v["rows"][0]["stamp"])
    videos = []
    for v in clips:
        rows = []
        for p in v["points"]:
            delta = (clock.ticks(p["time"]) - clock.ticks(v["clock"])) / 100
            strip = p["path"].with_suffix(".png")
            rows.append(
                dict(
                    **point(p),
                    offset=delta,
                    stamp=p["time"][:-1],
                    frame=p["n"],
                    pose=p["pose"],
                    strip=url(strip),
                )
            )
        videos.append(
            dict(
                rows=rows,
                focus=min(range(len(rows)), key=lambda i: abs(rows[i]["offset"])),
                span=v["span"] / 100,
                poses=v["poses"],
            )
        )
    context = dict(
        france=france,
        videos=videos,
        burden=[burden["baseline"], burden["limited"]["total"], burden["total"]],
    )
    template = Path(__file__).with_suffix(".html").read_text()
    check(template.count("__CLOCK_REPORT__") == 1)
    data = json.dumps(context, separators=(",", ":"), allow_nan=False).replace(
        "<", r"\u003c"
    )
    return template.replace("__CLOCK_REPORT__", data).encode()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    private_folder(args.output)
    work = measure(args.root)
    check(work == json.loads((args.output / "整图复核量.json").read_bytes()))
    from scripts import fire_opening_overlap as prior
    from scripts import fire_french_opening as french

    known = french.read(args.output / "法国", "inventory", french.INVENTORY)
    _, remaining = prior.overlap(known["groups"], prior.previous(args.root))
    page = render(args.output, args.source, work, remaining)
    print(clock.save(args.output / "首烟对照.html", page))
