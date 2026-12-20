"""Review-only smoke onset brackets from already frozen, per-camera comparisons.

Use python -m scripts.fire_blind_intervals COMPARISON_FOLDER REVIEW_EXPORT.
No video is opened, model is loaded or field decision is made. A recorded
capture time cannot establish inference, notification or operator latency.
"""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts import fire_blind_compare as compare, fire_blind_store as store
from scripts.fire_blind_archive import Clip, _first_minute
from scripts.fire_blind_infer import ARMS, Sequence, cached, check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_blind_time import difference, plus, valid_seconds


def _band(seconds):
    return "before_60" if seconds < 60 else "at_60" if seconds == 60 else "over_60"


def _interval(gap, elapsed, *, available, unresolved, truncated=False):
    """The unknown onset is bracketed by last clear and first visible, if both exist."""
    if elapsed is None:
        status = (
            "unresolved" if unresolved else "unavailable" if not available else "truncated" if truncated else "no_match"
        )
        return dict(status=status, from_visible=None, from_clear=None)
    check(available and valid_seconds(elapsed))
    check(gap is None or valid_seconds(gap))
    upper = plus(elapsed, gap) if gap is not None else None
    status = (
        "no_clear_bound"
        if upper is None
        else "crosses_60"
        if elapsed <= 60 < upper
        else _band(upper)
    )
    return dict(status=status, from_visible=elapsed, from_clear=upper)


def _sequence(case):
    decision, answer = store._decision(case["reviews"])
    check(
        decision in ("agreement", "adjudicated")
        and decision == case["decision"]
        and answer == case["answer"],
        "Review is not closed",
    )
    check(case["field_evidence"] is False and case["acceptance"] is False)
    times = tuple(plus(case["start_epoch"], t) for t in case["times"])
    if answer["verdict"] == "smoke":
        i, j = answer["first"], answer["last_clear"]
        check(
            type(i) is int
            and 0 <= i < len(times)
            and (j is None or type(j) is int and 0 <= j < i)
        )
        first = times[i]
        clear = None if j is None else times[j]
        check(
            first == case["first_visible_epoch"]
            and case["last_clear_epoch"] == clear
            and case["gap_seconds"] == (None if clear is None else difference(first, clear))
            and case["first_minute"] == _first_minute(times, answer),
            "Review clock changed",
        )
    # Clip is used solely to check the binding to the source digest in the plan.
    clip = Clip(Path("unused"), case["source_sha256"], times)
    return Sequence(case["id"], times, (clip.digest,), video=clip)


def _checked_score(folder, review):
    def read(name):
        path = folder / (name + ".json")
        check(not path.is_symlink() and path.is_file(), "Missing comparison file")
        return json.loads(path.read_bytes())

    check(
        review["acceptance"] is False
        and review["field_evidence"] is False
        and review["independent_fires"] is None
    )
    plan = read("plan")
    check(
        plan["binding"]
        == dict(mode="reviewed", manifest=review["seal"], reviews=digest(review))
        and plan["field_evidence"] is False
        and plan["acceptance"] is False,
        "Expected the exact completed review used in the blind comparison",
    )
    cases = review["cases"]
    store._manifest(
        dict(
            seal=review["seal"],
            cases=[{k: c[k] for k in ("id", "group", "times")} for c in cases],
        )
    )
    seqs = sorted((_sequence(c) for c in cases), key=lambda s: s.key)
    check([s.identity() for s in seqs] == plan["inputs"])
    index = read("index")
    check(index["run"] == digest(plan))
    packets = {s.key: cached(folder, s, index["run"]) for s in seqs}
    check(
        all(packets.values())
        and index["views"] == {k: digest(v) for k, v in packets.items()}
    )
    labels = compare.review_labels(review)
    result = read("comparison")
    scored = compare.score(packets, labels, "reviewed")
    check(
        result["index"] == digest(index)
        and result["labels"] == digest(labels)
        and all(result[k] == v for k, v in scored.items()),
        "Comparison differs from sealed results",
    )
    return result


def _window(detail, scope, truncated=False):
    table = {}
    for arm in ARMS:
        point = detail[scope][arm]
        table[arm] = _interval(
            detail["gap"],
            point["iou50"],
            available=point["available"] > 0,
            unresolved=detail["unresolved"] > 0,
            truncated=truncated,
        )
    return table


def _counts(views, scope):
    totals = {}
    for arm in ARMS:
        rows = [v[scope][arm] for v in views.values()]
        counts = {"status": Counter(r["status"] for r in rows)}
        for name in ("from_visible", "from_clear"):
            counts[name] = Counter(_band(r[name]) for r in rows if r[name] is not None)
        totals[arm] = counts
    return totals


def summarize(folder, review):
    """One camera sequence per unit. Dependency blocks must never act as incident IDs."""
    private_folder(folder)
    scored = _checked_score(folder, review)
    views = {}
    for case in review["cases"]:
        if case["answer"]["verdict"] != "smoke":
            continue
        key = case["id"]
        detail = scored["details"][key]
        window = case["first_minute"]
        end = plus(case["start_epoch"], case["times"][-1])
        truncated = difference(end, detail["first"]) < 60
        views[key] = dict(
            block=case["group"],
            gap=detail["gap"],
            unresolved=detail["unresolved"],
            no_following_capture=len(window) == 1,
            ends_before_60=truncated,
            **{scope: _window(detail, scope, truncated) for scope in ("all", "common")},
        )
    return dict(
        comparison=digest(scored),
        unit="camera_sequence",
        clock="capture_seconds",
        metric="same_frame_iou50",
        after_60_reviewed=False,
        notification_seconds=None,
        acceptance=False,
        field_evidence=False,
        independent_fires=None,
        reviewed=scored["views"],
        smoke_views=len(views),
        smoke_views_per_dependency_block=Counter(v["block"] for v in views.values()),
        no_clear_bound=sum(v["gap"] is None for v in views.values()),
        incomplete_minute=sum(bool(v["unresolved"]) for v in views.values()),
        all=_counts(views, "all"),
        common=_counts(views, "common"),
        views=views,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("export", type=Path)
    args = parser.parse_args()
    check(args.export.is_file() and not args.export.is_symlink())
    report = summarize(args.folder, json.loads(args.export.read_bytes()))
    freeze(args.folder / "capture-intervals.json", report)
    print("已核对", report["smoke_views"], "段可见烟雾录像的拍摄时间，未统计到警时间。")


if __name__ == "__main__":
    main()
