"""Private, read-only development comparison. No held-out mode or network access."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
from urllib.parse import quote

from scripts import fire_blind_compare as compare, fire_blind_infer as infer


def grid_limit(views, tiles):
    """Geometry alone, with perfect tile selection. Never score it as model output."""

    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    def iou(a, b):
        w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
        h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
        return w * h / (area(a) + area(b) - w * h)

    marks = [row["marks"] for view in views for row in view["rows"] if row["marks"]]
    peaks = [max(iou(a, b) for a in tiles for b in boxes) for boxes in marks]
    return dict(
        frames=len(peaks),
        attainable=sum(p >= 0.5 for p in peaks),
        best=max(peaks),
        too_small=sum(
            max(map(area, boxes)) < 0.5 * min(map(area, tiles)) for boxes in marks
        ),
    )


def load(root, folder, path, regions=None):
    from scripts import fire_sage as sage

    def read(name):
        return json.loads((folder / name).read_bytes())

    plan, index, result = (
        read(name + ".json") for name in ("plan", "index", "comparison")
    )
    infer.check(
        plan["binding"] == {"mode": "development"}
        and result["mode"] == "development"
        and index["run"] == infer.digest(plan)
        and result["index"] == infer.digest(index)
    )
    sequences = sorted(infer.development(root), key=lambda s: s.key)
    infer.check([s.identity() for s in sequences] == plan["inputs"])
    packets = {s.key: infer.cached(folder, s, index["run"]) for s in sequences}
    infer.check(
        all(packets.values())
        and index["views"] == {k: infer.digest(p) for k, p in packets.items()}
    )
    labels = compare.history_labels(root)
    scored = compare.score(packets, labels, "development")
    infer.check(
        result["labels"] == infer.digest(labels)
        and all(result[k] == v for k, v in scored.items())
    )
    infer.check(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()))
    views = []
    columns = list(infer.ARMS)
    recovered = {}
    if regions:
        from scripts import fire_sage_region_score as follow

        lock = follow.summary(root, folder, regions)
        infer.check(lock == json.loads((regions / "assessment.json").read_bytes()))
        selected = lock["primary"]
        after = lock["development"][selected]
        before = lock["development"]["baseline"]
        recovered = {
            k: t
            for k, t in after["all_positions"].items()
            if k not in before["all_positions"]
        }
        _, local = follow.regions.load_archive(root, folder)
        _, external = follow.regions.france(root)
        _, proposals = follow.outputs(regions, local + external)
        for key in ("all", "common"):
            scored["first_minute"][key]["refined"] = after["first_minute"][key][
                "temporal"
            ]
        scored["controls"]["interference"]["refined"] = after["interference"]
        columns.append("refined")
    for s in sequences:
        detail = scored["details"].get(s.key)
        label = labels[s.key]
        control = label["kind"] == "interference"
        if not detail and not control:
            continue
        first = 0 if control else detail["first"]
        title = (
            "干扰片段"
            if control
            else datetime.fromtimestamp(first, timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            )
        )
        rows = []
        for name, p, raw in zip(s.files, packets[s.key], s.frames(), strict=True):
            t = p["epoch"]
            if not control and not first <= t <= first + 60:
                continue
            source = (s.folder / name).resolve()
            infer.check(raw and source.is_relative_to(root.resolve()))
            url = quote(os.path.relpath(source, path.parent))
            _, boxes, _ = label["frames"][t]

            if regions:
                guess = follow.predict(proposals.get(p["sha256"]), selected)
                p = {**p, "refined": follow.followup(p, guess)}

            def arm(a):
                mark = p[a]
                fitted = compare.match(mark, boxes)
                if fitted is None:
                    return dict(text="无可比前帧")
                if not fitted[0]:
                    return dict(text="未提示")
                status = (
                    "有提示"
                    if not boxes
                    else "位置吻合"
                    if fitted[3]
                    else "覆盖烟羽中心"
                    if fitted[2]
                    else "位置偏离"
                )
                if a == "temporal" and not mark["alarm"]:
                    status += " · 复核"
                if a == "refined":
                    return dict(
                        text=status,
                        box=mark["box"],
                        added=not p["temporal"]["response"],
                    )
                return dict(text=status, box=mark["box"])

            rows.append(
                dict(
                    url=url,
                    t=round(t - first, 2),
                    marks=boxes,
                    arms=[arm(a) for a in columns],
                )
            )
        views.append(
            dict(
                title=title, control=control, rows=rows, recovered=recovered.get(s.key)
            )
        )
    views.sort(key=lambda v: (v["control"], v["title"]))
    infer.check(
        plan["recipe"]["sources"]["fire_sage.py"]
        == sha256(Path(sage.__file__).read_bytes()).hexdigest()
    )
    geometry = grid_limit(views, [sage.box(i) for i in range(len(sage.TILES))])
    infer.check(geometry["frames"] == scored["first_minute"]["all"]["marked_frames"])
    return dict(
        grid=geometry,
        refinement=regions is not None,
        views=views,
        metrics=scored["first_minute"],
        control=scored["controls"]["interference"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "folder", "path"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--regions", type=Path)
    args = parser.parse_args()
    data = load(args.root, args.folder, args.path, args.regions)
    template = Path(__file__).with_suffix(".html").read_text()
    body = template.replace(
        "<!--PAYLOAD-->", escape(infer.encode(data).decode(), quote=False)
    )
    infer.publish(args.path, body.encode())


if __name__ == "__main__":
    main()
