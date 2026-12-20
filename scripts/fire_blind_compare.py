"""Score immutable, paired camera decisions. This command never promotes a model."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.fire_blind_time import difference, plus
from scripts.fire_blind_infer import (
    ARMS,
    PARTS,
    NEGATIVE,
    Sequence,
    check,
    development,
    digest,
    freeze,
    replay,
)
from scripts.fire_blind_store import _overlap


def history_labels(root):
    """Development annotations. A missing box or nominal pre-onset frame is not clear."""
    from scripts import fire_crop_localization as loc

    labels = {}
    for part in PARTS[:-1]:
        _, name, _, marks = loc.SOURCES[part]
        for source, target in zip(
            loc.read(root, name), loc.read(root, marks), strict=True
        ):
            check(source["digest"] == target["digest"])
            key = digest([part, source["group"]])[:32]
            group = digest(["archive-day", target["event"]])[:32]
            entry = labels.setdefault(
                key, dict(group=group, kind="unmarked", gap=None, frames={})
            )
            stamp = source["stamp"]
            check(entry["group"] == group and stamp not in entry["frames"])
            status = target["box_status"]
            if status in ("annotated", "multiple"):
                boxes = target.get("boxes") or [target["box"]]
                check((len(boxes) > 1) == (status == "multiple") and target["t"] >= 0)
                entry["kind"] = "smoke"
                verdict = "smoke"
            else:
                check(status in ("pre_onset", "missing_annotation", "omitted"))
                boxes = []
                verdict = "unknown"
            entry["frames"][stamp] = (verdict, boxes, source["digest"])
    raw = (root / "样本库/negative.json").read_bytes()
    check(sha256(raw).hexdigest() == NEGATIVE)
    for r in json.loads(raw):
        check(r["clock"] == "playback" and r["truth"] == 0)
        key = digest(["negative", r["group"]])[:32]
        view = labels.setdefault(
            key, dict(group=key, kind="interference", gap=None, frames={})
        )
        check(r["timestamp"] not in view["frames"])
        view["frames"][r["timestamp"]] = ("interference", [], r["sha256"])
    return labels


def closed(archive, store):
    check(getattr(archive, "allow_model_access", True), "Review-only footage")
    snapshot = archive.snapshot(store)
    check(
        snapshot["cases"]
        and all(
            c["decision"] in ("agreement", "adjudicated") and c["answer"]
            for c in snapshot["cases"]
        ),
        "Complete every review and adjudication before replay",
    )
    return snapshot


def review_labels(snapshot):
    check(snapshot.get("allow_model_access", True), "Review-only footage")
    labels = {}
    for c in snapshot["cases"]:
        kind = c["answer"]["verdict"]
        check(kind in ("clear", "uncertain", "smoke"))
        times = [plus(c["start_epoch"], t) for t in c["times"]]
        frames = {t: (kind if kind != "smoke" else "unknown", [], None) for t in times}
        if kind == "smoke":
            first = c["first_visible_epoch"]
            check(
                [x["epoch"] for x in c["first_minute"]]
                == [t for t in times if 0 <= difference(t, first) <= 60]
            )
            for x in c["first_minute"]:
                check(
                    times[x["frame"]] == x["epoch"]
                    and x["elapsed"] == difference(x["epoch"], first)
                )
                frames[x["epoch"]] = (x["verdict"], x["boxes"], None)
            check(frames[first][0] == "smoke")
        labels[c["id"]] = dict(
            group=c["group"], kind=kind, gap=c["gap_seconds"], frames=frames
        )
    return labels


def valid(box):
    return (
        isinstance(box, list)
        and len(box) == 4
        and all(type(v) in (int, float) for v in box)
        and 0 <= box[0] < box[2] <= 1
        and 0 <= box[1] < box[3] <= 1
    )


def match(pred, boxes):
    """Response, predicted centre inside a mark, mark centre covered, precise IoU."""
    if pred is None:
        return None
    box = pred["box"]
    check(type(pred["response"]) is bool and pred["response"] == (box is not None))
    if not box:
        return (False,) * 4
    check(valid(box))

    def inside(p, q):
        return q[0] <= (p[0] + p[2]) / 2 <= q[2] and q[1] <= (p[1] + p[3]) / 2 <= q[3]

    return (
        True,
        any(inside(box, b) for b in boxes),
        any(inside(b, box) for b in boxes),
        any(_overlap(box, b) for b in boxes),
    )


MEASURES = ("response", "center", "covered", "iou50")


def window(rows, origin, common):
    candidates = [
        r
        for r in rows
        if 0 <= difference(r["epoch"], origin) <= 60
        and r["verdict"] == "smoke"
        and (not common or r["complete"])
    ]
    result = {"marked_frames": len(candidates)}
    for arm in ARMS:
        eligible = [r for r in candidates if r[arm] is not None]
        delays = {
            name: min(
                (difference(r["epoch"], origin) for r in eligible if r[arm][i]), default=None
            )
            for i, name in enumerate(MEASURES)
        }
        result[arm] = dict(available=len(eligible), **delays)
    return result


def aggregate(records):
    return dict(
        units=len(records),
        marked_frames=sum(x["marked_frames"] for x in records),
        **{
            arm: dict(
                available=sum(x[arm]["available"] > 0 for x in records),
                **{k: sum(x[arm][k] is not None for x in records) for k in MEASURES},
            )
            for arm in ARMS
        },
    )


def score(packets, labels, mode):
    check(
        packets.keys() == labels.keys()
        and packets
        and mode in ("development", "reviewed")
    )
    groups = defaultdict(list)
    examples = {}
    kinds = Counter()
    judged = Counter()
    timing = Counter()
    paired = Counter()
    controls = {
        kind: {arm: Counter() for arm in ARMS} for kind in ("clear", "interference")
    }
    by_frame = {arm: Counter() for arm in ARMS}
    before = {arm: Counter() for arm in ARMS}
    observed = set()
    for key, sequence in packets.items():
        info = labels[key]
        kind = info["kind"]
        kinds[kind] += 1
        check([r["epoch"] for r in sequence] == sorted(info["frames"]) and sequence)
        rows = []
        per_view = {}
        for p in sequence:
            when = p["epoch"]
            check((when, p["sha256"]) not in observed, "Repeated capture")
            observed.add((when, p["sha256"]))
            verdict, boxes, h = info["frames"][when]
            check(h is None or h == p["sha256"], "Shifted image")
            check(
                verdict
                in ("unknown", "missing", "smoke", "clear", "uncertain", "interference")
                and (verdict == "smoke") == bool(boxes)
                and all(valid(b) for b in boxes)
            )
            judged[verdict] += 1
            values = {arm: match(p[arm], boxes) for arm in ARMS}
            check(all(values[a] is not None for a in ARMS[1:]))
            if p["smokeynet"] is not None:
                gap = p["smokeynet"]["gap"]
                past = p["smokeynet"]["previous"]
                check(
                    48 <= gap <= 72
                    and past != p["sha256"]
                    and any(
                        sha == past and abs(difference(when, t) - gap) < 1e-6
                        for t, sha in per_view.items()
                    ),
                    "Unmatched prior frame",
                )
                paired["exact60" if gap == 60 else "near60"] += 1
            else:
                paired["missing"] += 1
            per_view[when] = p["sha256"]
            rows.append(
                dict(
                    epoch=when,
                    verdict=verdict,
                    complete=all(v is not None for v in values.values()),
                    **values,
                )
            )
        for arm in ARMS:
            valid_rows = [r for r in rows if r[arm] is not None]
            positive = [r for r in valid_rows if r["verdict"] == "smoke"]
            by_frame[arm].update(
                available=len(valid_rows),
                responses=sum(r[arm][0] for r in valid_rows),
                marked_available=len(positive),
                **{k: sum(r[arm][i] for r in positive) for i, k in enumerate(MEASURES)},
            )
            if kind in controls:
                n = sum(r[arm][0] for r in valid_rows)
                controls[kind][arm].update(
                    frames=len(rows),
                    available=len(valid_rows),
                    responses=n,
                    views=1,
                    eligible_views=int(bool(valid_rows)),
                    responding_views=int(n > 0),
                )
        if kind != "smoke":
            continue
        start = min(r["epoch"] for r in rows if r["verdict"] == "smoke")
        minute = [r for r in rows if 0 <= difference(r["epoch"], start) <= 60]
        for arm in ARMS:
            earlier = [
                r[arm] for r in rows if r["epoch"] < start and r[arm] is not None
            ]
            before[arm].update(
                available=len(earlier),
                responses=sum(v[0] for v in earlier),
                eligible_views=int(bool(earlier)),
                responding_views=int(any(v[0] for v in earlier)),
            )
        gap = info["gap"]
        timing[
            "no_lower_bound"
            if gap is None
            else "gap_over_60"
            if gap > 60
            else "bracketed"
        ] += 1
        timing["ends_before_60"] += int(difference(rows[-1]["epoch"], start) < 60)
        timing["no_following_capture"] += int(len(minute) == 1)
        timing["unresolved_within_minute"] += int(
            any(r["verdict"] not in ("clear", "smoke") for r in minute)
        )
        groups[info["group"]].extend(minute)
        examples[key] = dict(
            first=start,
            gap=gap,
            frames=len(minute),
            unresolved=sum(r["verdict"] not in ("clear", "smoke") for r in minute),
            all=window(minute, start, False),
            common=window(minute, start, True),
        )

    def summary(windows):
        return {
            name: aggregate([x[name] for x in windows if x[name]["marked_frames"]])
            for name in ("all", "common")
        }

    result = dict(
        mode=mode,
        acceptance=False,
        field_evidence=False,
        independent_fires=None,
        first="earliest_annotation"
        if mode == "development"
        else "first_visible_reviewed",
        views=kinds,
        frames=judged,
        paired=paired,
        by_frame=by_frame,
        before_first_mark=before,
        controls=controls,
        timing=timing,
        first_minute=summary(list(examples.values())),
        details=examples,
    )
    # A date is a diagnostic slice only. Held-out dependency blocks are never counted as fires.
    if mode == "development":
        dates = []
        for rows in groups.values():
            epoch = min(r["epoch"] for r in rows)
            dates.append(
                dict(all=window(rows, epoch, False), common=window(rows, epoch, True))
            )
        result["archive_dates"] = summary(dates)
    return result


def compare(root, folder, workers, *, archive=None, store=None):
    if archive is None:
        check(store is None)
        binding = {"mode": "development"}
        sequences = development(root)
    else:
        check(store is not None)
        binding = dict(
            mode="reviewed",
            manifest=archive.manifest["seal"],
            reviews=digest(closed(archive, store)),
        )
        sequences = [
            Sequence(k, v.epochs, (v.digest,), video=v)
            for k, v in archive.clips.items()
        ]
    # Cached runs must still refer to intact source media. Never decode pending reviews.
    if (folder / "plan.json").is_file():
        from scripts.fire_archive_clips import read

        for seq in sequences:
            if seq.video is not None:
                read(seq.video.path, seq.video.digest)
            else:
                for _ in seq.frames():
                    pass
    index, packets = replay(folder, root, sequences, binding, workers)
    if archive is None:
        labels = history_labels(root)
    else:
        frozen = closed(archive, store)
        check(digest(frozen) == binding["reviews"], "Review changed")
        labels = review_labels(frozen)
    result = score(packets, labels, binding["mode"])
    result.update(
        index=index,
        labels=digest(labels),
        scorer={
            name: sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in (
                "fire_blind_compare.py",
                "fire_blind_store.py",
                "fire_blind_archive.py",
                "fire_blind_time.py",
                "fire_crop_localization.py",
            )
        },
    )
    freeze(folder / "comparison.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("development", "reviewed"))
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--workers", type=int, default=2, choices=range(1, 9))
    args = parser.parse_args()
    archive = store = None
    if args.mode == "reviewed":
        from scripts.fire_blind_archive import load_pack
        from scripts.fire_blind_server import private_folder, reopen

        if not args.state:
            parser.error("reviewed requires --state")
        private_folder(args.state)
        archive = load_pack(
            args.root, (args.state / "mapping").read_bytes(), verify_bytes=False
        )
        store = reopen(args.state, archive)
    elif args.state:
        parser.error("development does not accept --state")
    result = compare(args.root, args.output, args.workers, archive=archive, store=store)
    print(json.dumps(result["first_minute"]))


if __name__ == "__main__":
    main()
