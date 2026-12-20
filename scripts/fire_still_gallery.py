"""Make a private offline gallery from the frozen development assessment only."""

import argparse
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
from urllib.parse import quote

from scripts import fire_still_assess as assess, fire_still_cost as cost
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, encode
from scripts.fire_blind_server import publish

REPORT = "97c04c50aa1d22048b4b63fe87a606825dd9687d34c70530f564ed5891cda23a"
METHODS = ("strict", "single", "confirmed", "agreement", "base81")


def frozen(path, pin):
    check(path.is_file() and not path.is_symlink())
    return json.loads(read(path, pin))


def false_alarms(root, folder, policy):
    # Use the archived model outputs, never a new training run or a current selection.
    source = folder / "单帧预测"
    pins = policy["features"]
    plan = frozen(source / "plan.json", pins["plan"])
    index = frozen(source / "france.json", pins["france"])
    check(not plan["field_evidence"] and not plan["acceptance"] and not plan["history"])
    check(index["plan"] == pins["plan"])
    agreement = frozen(folder / "互证/predictions.json", policy["predictions"])
    strict = frozen(folder / "严格互证.json", policy["strict"])
    names = {r["key"]: r["file"] for r in assess.stills.records(root)}
    wanted = {key for key, _, boxes in assess.france.references(root) if boxes == []}
    check(len(wanted) == 712 and wanted <= names.keys())
    keys = plan["folds"]["france"]
    check(sorted(names) == keys)
    batch = plan["block"]
    check(batch > 0 and len(index["blocks"]) == (len(keys) + batch - 1) // batch)
    for n, pin in enumerate(index["blocks"]):
        start = n * batch
        block = frozen(source / f"france-{start:04d}.json", pin)
        check(
            block["plan"] == pins["plan"]
            and list(block["rows"]) == keys[start : start + batch]
        )
        for key, one in block["rows"].items():
            if key not in wanted:
                continue
            check(one["prompt"] == (one["logit"] > plan["threshold"]))
            predictions = assess.decide(one, agreement[key], strict[key])
            if any(predictions.values()):
                yield key, root / names[key], predictions


def periods(root, folder, row):
    parts, _ = assess.choices(folder)
    observations = cost.observations(root, folder, parts)
    items = [
        dict(r, reported=bool(r["base"] or r["proposals"]["strict"]))
        for r in observations
    ]
    sources = {}
    for split in ("watch", "clear"):
        base, manifest, *_ = cost.loc.SOURCES[split]
        for image in cost.loc.read(root, manifest):
            sources[image["digest"]] = root / base / image["file"]
    output = []
    for episode in cost.loc.episodes(items):
        if episode["had_base"]:
            continue
        frames = [
            r
            for r in items
            if r["group"] == episode["group"]
            and episode["start"] - 65 <= r["stamp"] <= episode["end"] + 65
        ]
        start = next(i for i, r in enumerate(frames) if r["stamp"] == episode["start"])
        check(sum(r["reported"] for r in frames) == episode["frames"])
        views = []
        for frame in frames:
            key = frame["key"]
            title = datetime.fromtimestamp(frame["stamp"], timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            )
            views.append(row(sources[key], key, [], frame["proposals"], title))
        output.append(dict(views=views, start=start, count=episode["frames"]))
    check(len(output) == 3)
    return output


def build(root, folder, output):
    root, folder = root.resolve(), folder.resolve()
    check(
        not output.is_symlink()
        and not output.exists()
        and output.resolve().is_relative_to(root)
    )
    report = frozen(folder / "单帧比较.json", REPORT)
    policy = frozen(folder / "对照口径.json", report["plan"])
    check(
        all(not x["field_evidence"] and not x["acceptance"] for x in (report, policy))
    )
    check(report["independent_fires"] is None)
    labels = assess.compare.history_labels(root)
    sources = {s.key: s for s in assess.infer.development(root)}

    def row(path, key, marks, guesses, title, missing=False):
        path = path.resolve()
        check(
            path.is_relative_to(root)
            and path.is_file()
            and 0 < path.stat().st_size < 20 * 1024**2
        )
        read(path, key)
        check(all(assess.compare.valid(box) for box in marks))
        arms = []
        for method in METHODS:
            box = guesses[method]
            hits = assess.matches(box, marks)
            arms.append(dict(box=box, **hits))
        return dict(
            url=quote(os.path.relpath(path, output.resolve().parent)),
            title=title,
            missing=missing,
            marks=marks,
            arms=arms,
        )

    positives = []
    for group in report["groups"]:
        if group["control"]:
            continue
        seq = sources[group["id"]]
        label = labels[seq.key]
        first = group["rows"][0]
        check(first["elapsed"] == 0 and seq.video is None and label["kind"] == "smoke")
        t = min(t for t, v in label["frames"].items() if v[0] == "smoke")
        i = seq.epochs.index(t)
        _, marks, key = label["frames"][t]
        check(key == seq.hashes[i] == first["key"] and marks)
        title = datetime.fromtimestamp(t, timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )
        decisions = policy["decisions"][key]
        check(
            all(
                assess.matches(decisions[m], marks) == first["hits"][m] for m in METHODS
            )
        )
        positives.append(
            row(
                seq.folder / seq.files[i],
                key,
                marks,
                decisions,
                title,
                group["missing"],
            )
        )
    positives.sort(key=lambda item: item["title"])
    missing = [r for r in positives if r["missing"]]
    baseline = frozen(folder / "原模型/baseline.json", policy["baseline"])["rows"]
    negatives = []
    for path_key, path, pred in false_alarms(root, folder, policy):
        added = pred["strict"] is not None and not baseline[path_key]
        negatives.append(dict(row(path, path_key, [], pred, "已确认无烟"), added=added))
    negative_counts = report["external"]["negative"]["arms"]
    check(
        sum(r["added"] for r in negatives)
        == negative_counts["plus_strict"]["response"]
        - negative_counts["current"]["response"]
        == 9
    )
    check(len(positives) == 50 and len(missing) == 7)
    check(
        len({r["url"] for r in positives + negatives})
        == len(positives) + len(negatives)
    )
    for batch, metrics in (
        (positives, report["smoke"]["all_first"]),
        (missing, report["smoke"]["missing_first"]),
        (negatives, report["external"]["negative"]),
    ):
        for i, name in enumerate(METHODS):
            for v in assess.MEASURES:
                check(sum(r["arms"][i][v] for r in batch) == metrics["arms"][name][v])
    return dict(
        periods=periods(root, folder, row),
        positive=positives,
        negative=negatives,
        total=report["external"]["negative"]["units"],
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "folder", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    data = build(args.root, args.folder, args.output)
    template = Path(__file__).with_suffix(".html").read_text()
    check(template.count("<!--PAYLOAD-->") == 1)
    publish(
        args.output,
        template.replace(
            "<!--PAYLOAD-->", escape(encode(data).decode(), quote=False)
        ).encode(),
    )
    print("Verified gallery", len(data["positive"]), len(data["negative"]))


if __name__ == "__main__":
    main()
