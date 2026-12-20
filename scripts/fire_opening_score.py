"""Opening-minute development comparison at camera time. Never grant a release decision."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import median
from scripts import fire_blind_infer as archive, fire_blind_compare as compare
from scripts import fire_projectx_clock as clock, fire_opening_run as run
from scripts import fire_sage_region_score as regional
from scripts import fire_french_opening as french
from scripts.fire_opening_burden import weak
from scripts.fire_blind_infer import check, digest, freeze

# This exact previously exposed batch was scored before the status-strip change.
PINS = {
    "projectx": (
        "35d64f9a9af4fbd8e995770df4b8d45783b490e77c67a116a63899441625638e",
        "bca4aadc4e12af27986b4b5eaec864e01df08f7777504092b34236358020caf5",
    ),
    "france": (
        "c2d610a12052588bb8f647705984f3e2935ea041f7b8daeeaf85762a41128306",
        "bcd6bbaa2e71444d9cff18b825f65e835c46cac680259461570c81b6f9a9fd81",
    ),
}
CLOCK_PIN = clock.CLOCK_PIN
ARMS = (*archive.ARMS, "raccoon", "both-scales", "plus-full", "assisted")


def load(folder, out, kind):
    seqs = run.inputs(folder, kind)
    primary, secondary = PINS[kind]
    base = clock.read(out / "base/index.json", primary)
    plan = clock.read(out / "base/plan.json", base["run"])
    check(plan["inputs"] == [s.identity() for s in sorted(seqs, key=lambda v: v.key)])
    check(plan["binding"] == dict(mode="development", source=kind, angle_reset=True))
    check(plan["acceptance"] is False and plan["field_evidence"] is False)
    packets = {s.key: archive.cached(out / "base", s, base["run"]) for s in seqs}
    check(
        all(packets.values())
        and {k: digest(v) for k, v in packets.items()} == base["views"]
    )
    aux = clock.read(out / "full/index.json", secondary)
    recipe = clock.read(out / "full/plan.json", aux["run"])
    check(
        recipe["index"] == primary
        and not recipe["field_evidence"]
        and not recipe["acceptance"]
    )
    extra = {}
    for file in (out / "full").glob("*.json"):
        if file.name in ("index.json", "plan.json"):
            continue
        check(not file.is_symlink())
        items = json.loads(file.read_bytes())
        check(items["checksum"] == digest([aux["run"], items["rows"]]))
        for row in items["rows"]:
            check(row["key"] not in extra)
            extra[row["key"]] = row
    check(aux["results"] == digest(extra))
    by_image = {}
    for s in seqs:
        for row, name in zip(packets[s.key], s.files, strict=True):
            h = row["sha256"]
            path = s.folder / name
            check(
                not path.is_symlink()
                and clock.source.file_hash(path) == h
                and h not in by_image
            )
            by_image[h] = dict(
                path=path, stamp=row["epoch"], decisions=decisions(row, extra[h])
            )
    check(by_image.keys() == extra.keys())
    return by_image


def decisions(row, extra):
    top = extra["top"]
    box = top[1] if top and top[0] >= 0.5 else None
    tile = regional.predict(extra["scores"], "both-scales")
    return dict(
        **{arm: row[arm] for arm in archive.ARMS},
        raccoon=dict(response=bool(box), box=box),
        **{
            "both-scales": regional.followup(row, tile),
            "plus-full": regional.followup(row, box),
            "assisted": regional.followup(
                row,
                box
                if weak(row["yolo11n"]["score"], row["temporal"]["secondary"])
                else None,
            ),
        },
    )


def french_views(folder, by_image):
    labels = french.labels(folder)
    views = []
    for key in sorted(labels):
        item = labels[key]
        origin = min(t for t, (flag, _, _) in item["frames"].items() if flag == "smoke")
        points = []
        for at, (flag, marks, h) in sorted(item["frames"].items()):
            check((flag == "smoke") == bool(marks) == (origin <= at < origin + 60))
            view = by_image[h]
            check(view["stamp"] == at)
            points.append(dict(**view, offset=at - origin, marks=marks))
        check(-60 < max(v["offset"] for v in points if v["offset"] < 0) < 0)
        views.append(dict(key=key, day=item["group"], points=points))
    return views


def evaluate(points, arm):
    pre, positive = [], []
    for frame in points:
        result = compare.match(frame["decisions"][arm], frame["marks"])
        if frame["marks"]:
            positive.append((frame["offset"], result))
        else:
            pre.append((frame["offset"], result))
    check(len(positive) >= 2 and positive[0][0] == 0 and pre[-1][0] < 0)

    def earliest(metric):
        return next((t for t, v in positive if v and v[metric]), None)

    first = earliest(3)
    early = any(v and v[0] for _, v in pre)
    return dict(
        marked=len(positive),
        available=sum(v is not None for _, v in positive),
        proposals=sum(bool(v and v[0]) for _, v in positive),
        matched=sum(bool(v and v[3]) for _, v in positive),
        response=earliest(0),
        covered=earliest(2),
        precise=first,
        pre=early,
        pre_count=sum(bool(v and v[0]) for _, v in pre),
        initial=first == 0,
        first_available=positive[0][1] is not None,
        # A sensitivity check only. No assertion that an unmarked image is smoke-free.
        within_from_previous=first is not None and first - pre[-1][0] < 60,
        no_prior=first is not None and not early,
    )


def compare_views(views):
    by_view = {v["key"]: {a: evaluate(v["points"], a) for a in ARMS} for v in views}
    total = {}
    for arm in ARMS:
        records = [v[arm] for v in by_view.values()]
        counts = {
            k: sum(r[k] for r in records)
            for k in (
                "marked",
                "available",
                "proposals",
                "matched",
                "pre",
                "pre_count",
                "initial",
                "first_available",
                "within_from_previous",
                "no_prior",
            )
        }
        counts.update(
            {
                k: sum(r[k] is not None for r in records)
                for k in ("response", "covered", "precise")
            }
        )
        counts.update(
            eligible=sum(bool(r["available"]) for r in records),
            days_with_match=len(
                {
                    v["day"]
                    for v in views
                    if by_view[v["key"]][arm]["precise"] is not None
                }
            ),
        )
        total[arm] = counts
    changes = {}
    for arm in ARMS:
        diff = Counter()
        for entry in by_view.values():
            t = entry["temporal"]["precise"]
            x = entry[arm]["precise"]
            if t is None and x is not None:
                diff["gained"] += 1
            if t is not None and x is None:
                diff["lost"] += 1
            if t is not None and x is not None:
                diff["earlier"] += int(x < t)
                diff["later"] += int(x > t)
        changes[arm] = dict(diff)
    common = [
        dict(
            v,
            points=[
                f
                for f in v["points"]
                if f["marks"] and f["decisions"]["smokeynet"] is not None
            ],
        )
        for v in views
    ]
    common = [v for v in common if v["points"]]
    matched = {
        a: sum(
            any(compare.match(f["decisions"][a], f["marks"])[3] for f in v["points"])
            for v in common
        )
        for a in ARMS
    }
    return dict(
        by_view=by_view,
        results=total,
        changes=changes,
        comparable=dict(
            views=len(common),
            frames=sum(len(v["points"]) for v in common),
            matched=matched,
        ),
    )


def elapsed(points, origin):
    check(all(t >= origin and t - origin < 6000 for t, _ in points))
    return {
        arm: next(
            (t - origin for t, row in points if row[arm] and row[arm]["response"]), None
        )
        for arm in ARMS
    }


def from_clocks(folder, source, images):
    catalog = clock.read(folder / "index.json", CLOCK_PIN)
    rows = []
    total = Counter()
    intervals = []
    for entry in clock.records(source):
        key = entry["id"]
        data = clock.read(folder / key / "clock.json", catalog["clocks"][key])
        check(data["video"] == entry["raw"])
        frames = data["frames"]
        start = entry["first"]
        number = entry["delta"]
        counts = Counter(
            raw=len(frames),
            read=sum(bool(v[1]) for v in frames),
            window=sum(bool(v[2]) for v in frames),
        )
        kept = {i for indices in clock.segments(frames) for i in indices}
        counts["unique"] = len(kept)
        points = []
        for i, (_, stamp, h) in enumerate(frames):
            if i and stamp and frames[i - 1][1]:
                gap = clock.ticks(stamp[0]) - clock.ticks(frames[i - 1][1][0])
                if gap > 0:
                    intervals.append(gap)
                elif gap == 0:
                    counts["same_clock"] += 1
                else:
                    counts["backwards"] += 1
            if not h:
                continue
            if i in kept:
                record = images[h]
                check(record["stamp"] == clock.ticks(stamp[0]) / 100)
                points.append(dict(**record, n=i, time=stamp[0], pose=stamp[1]))
        total.update(counts)
        # CVAT may have skipped frames. These offsets are a sensitivity analysis,
        # not a recovered correspondence. No precision or onset score is assigned.
        origins = [frames[i][1] for i in range(start, start + number + 1)]
        check(all(origins))
        anchors = [clock.ticks(v[0]) for v in origins]
        variants = []
        for t in anchors:
            seq = [
                (clock.ticks(row["time"]), row["decisions"])
                for row in points
                if 0 <= clock.ticks(row["time"]) - t < 6000
            ]
            check(seq)
            variants.append(elapsed(seq, t))
        actual = anchors[0]
        rows.append(
            dict(
                key=key,
                origin=start,
                delta=number,
                span=max(anchors) - min(anchors),
                date_changed=entry["day"]
                != datetime.fromisoformat(origins[0][0]).strftime("%Y%m%d"),
                poses=len(set(v[1] for v in origins)),
                clock=origins[0][0],
                variants=variants,
                before={
                    a: any(
                        clock.ticks(f["time"]) < actual
                        and f["decisions"][a]
                        and f["decisions"][a]["response"]
                        for f in points
                    )
                    for a in ARMS
                },
                counts=counts,
                points=points,
            )
        )
    check(len(images) == total["unique"])
    stats = {
        a: dict(
            before=sum(row["before"][a] for row in rows),
            every=sum(all(v[a] is not None for v in row["variants"]) for row in rows),
            some=sum(any(v[a] is not None for v in row["variants"]) for row in rows),
        )
        for a in ARMS
    }
    return rows, dict(
        clips=[{k: v for k, v in row.items() if k != "points"} for row in rows],
        totals=total,
        clock_gap_cs=median(intervals),
        date_mismatch=sum(r["date_changed"] for r in rows),
        different_pose=sum(r["poses"] > 1 for r in rows),
        max_span_cs=max(r["span"] for r in rows),
        response=stats,
    )


def build(root, source):
    views = french_views(
        root / "法国", load(root / "法国", root / "法国判读", "france")
    )
    videos, stats = from_clocks(
        root / "原片", source, load(root / "原片", root / "原片判读", "projectx")
    )
    doc = dict(
        inputs=PINS,
        france=compare_views(views),
        projectx=stats,
        acceptance=False,
        field_evidence=False,
        independent_fires=None,
    )
    freeze(root / "联合复测.json", doc)
    print(
        "Cameras",
        len(views),
        "raw clips",
        len(videos),
        "frames",
        stats["totals"]["unique"],
    )
    return views, videos, doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    build(args.output, args.source)
