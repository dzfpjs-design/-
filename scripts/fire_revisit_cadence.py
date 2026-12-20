"""Compare immediate and timed follow-up reads on the opened FIRESENSE JPEGs only."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path

from generic_agents import smoke_detector as detector
from generic_agents import smoke_fixed_view as fixed
from generic_agents.smoke_sequence import SmokeFrame, _aligned
from scripts import fire_burst_sources as source
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder

WAITS = (0, 2, 5, 10, 30)
LIMIT = 60
MOVING = frozenset(("pos01", "pos04", "pos09", "pos10", "pos11", "pos12", "pos13"))
EPOCH = datetime(2000, 1, 1, tzinfo=timezone.utc)


def usable(name, index):
    # Raw frame index, not resampled row number.
    return name != "pos05" or index < 36


def candidate_boxes(obs):
    boxes = []
    if obs.score >= 0.2 and obs.box and not detector._broad(obs.box):
        boxes.append(obs.box)
    if detector._secondary_candidate(obs, 0.5):
        boxes.append(obs.second_box)
    return boxes


def weak_signal(current, image, history):
    # Only narrow weak regions can meet the single-frame or secondary-repeat rule.
    frame = current.observation
    if frame.score >= 0.5 or not candidate_boxes(frame):
        return False
    priors = fixed.comparable_views(current, history)
    decision = detector._judge(frame, tuple(row.observation for row in priors), 0.5)
    frozen = False
    for row in reversed(history):
        elapsed = (frame.captured_at - row.observation.captured_at).total_seconds()
        if row.pixels_sha256 != current.pixels_sha256 or elapsed > 180:
            break
        if elapsed >= 2 and row is not history[-1]:
            frozen = True
            break
    diag = detector._observation(decision, image, frozen=frozen)
    return not diag["follow_up"] and diag["observation_issue"] in (
        "single_frame",
        "secondary_repeat",
    )


def match(a, b):
    boxes = candidate_boxes(b)
    before = candidate_boxes(a)
    if not boxes:
        return "no_repeat"
    overlaps = [(x, y) for x in before for y in boxes]
    if not any(_aligned(x, y, 0.40) for x, y in overlaps):
        return "shifted"
    if not any(_aligned(x, y, 0.40) and not _aligned(x, y, 0.90) for x, y in overlaps):
        return "stationary"
    return "supported"


def choose(views, index, delay, compare):
    # Delay zero always consumes the very next frame, even if too early.
    first = views[index]
    attempted = False
    for j in range(index + 1, len(views)):
        second = views[j]
        seconds = (
            second.observation.captured_at - first.observation.captured_at
        ).total_seconds()
        check(seconds > 0)
        if seconds > LIMIT:
            break
        if seconds < delay:
            continue
        attempted = True
        if compare(j):
            return j, match(first.observation, second.observation)
        if not delay:
            return j, "too_soon" if seconds < 2 else "incomparable"
    return None, "incomparable" if attempted else "no_next"


def analyze(name, meta, items, root):
    samples = []
    views = []
    removed = []
    for row, raw in source.frames(root, meta, items):
        if not usable(name, row["frame"]):
            removed.append(row["frame"])
            continue
        obs = SmokeFrame(
            "archive",
            name,
            name,
            row["jpeg"],
            EPOCH + timedelta(seconds=row["media"]),
            row["primary"],
            row["box"],
            row["secondary"],
            row["secondary_box"],
        )
        check(not views or obs.captured_at > views[-1].observation.captured_at)
        image = detector._decode(raw)
        view = fixed.camera_view(obs, image)
        check(row["alarm"] == (obs.score >= 0.5))
        weak = weak_signal(view, image, views[-32:])
        samples.append(
            dict(
                frame=row["frame"],
                seconds=row["media"],
                jpeg=row["jpeg"],
                alarm=row["alarm"],
                weak=weak,
            )
        )
        views.append(view)
    for i, r in enumerate(samples):
        if not r["weak"]:
            continue
        cache = {}

        def compatible(j):
            if j not in cache:
                cache[j] = bool(fixed.comparable_views(views[j], [views[i]]))
            return cache[j]

        r["next"] = {}
        for delay in WAITS:
            other, status = choose(views, i, delay, compatible)
            r["next"][str(delay)] = dict(row=other, status=status)
    return dict(
        name=name,
        source=meta["sha256"],
        moving=name in MOVING,
        samples=samples,
        excluded=removed,
    )


def periods(times):
    # Same-camera observation bursts, not independent fire incidents.
    return sum(i == 0 or t - times[i - 1] > 5 for i, t in enumerate(times))


def totals(clips, delay):
    reasons = Counter()
    tally = Counter()
    for clip in clips:
        samples = clip["samples"]
        alert = next((s["seconds"] for s in samples if s["alarm"]), None)
        cases = [s for s in samples if s["weak"]]
        matched = []
        seen = set()
        for r in cases:
            action = r["next"][str(delay)]
            status = action["status"]
            reasons[status] += 1
            if action["row"] is not None:
                seen.add(action["row"])
            if status == "supported":
                matched.append(samples[action["row"]]["seconds"])
        t = [r["seconds"] for r in cases]
        tally.update(
            dict(
                clips=1,
                alerts=int(alert is not None),
                requests=len(cases),
                request_periods=periods(t),
                request_clips=int(bool(cases)),
                distinct_reads=len(seen),
                supported_periods=periods(sorted(matched)),
                supported_clips=int(bool(matched)),
                weak_before=int(alert is not None and any(x < alert for x in t)),
                supported_before=int(
                    alert is not None and any(x < alert for x in matched)
                ),
                supported_without_alert=int(alert is None and bool(matched)),
            )
        )
    return dict(**tally, reasons=dict(reasons))


def run(root, previous, out):
    import cv2

    cv2.setNumThreads(1)
    out.mkdir(exist_ok=True, mode=0o700)
    private_folder(out)
    exposures = list(source.exposures(root, previous))
    check(
        [k for k, _, _ in exposures] == list(source.SITES)
        and sum(len(v) for _, _, v in exposures) == 2865
    )
    with ThreadPoolExecutor(4) as pool:
        tasks = [
            pool.submit(analyze, name, meta, items, root)
            for name, meta, items in exposures
        ]
        clips = [f.result() for f in tasks]
    check(sum(len(x["samples"]) + len(x["excluded"]) for x in clips) == 2865)
    check(all(x["name"] == "pos05" or not x["excluded"] for x in clips))
    packet = freeze(
        out / "cadence.json",
        dict(
            code={
                Path(p).name: sha256(Path(p).read_bytes()).hexdigest()
                for p in (
                    __file__,
                    source.__file__,
                    fixed.__file__,
                    detector.__file__,
                    Path(detector.__file__).with_name("smoke_triage.py"),
                    Path(detector.__file__).with_name("smoke_sequence.py"),
                )
            },
            pairs=source.PAIRED,
            delays=WAITS,
            deadline=LIMIT,
            clips=clips,
            acceptance=False,
            field_evidence=False,
        ),
    )
    groups = {
        "all": clips,
        "positive": [c for c in clips if c["name"].startswith("pos")],
        "negative": [c for c in clips if c["name"].startswith("neg")],
        "moving": [c for c in clips if c["moving"]],
        "other_positive": [
            c for c in clips if c["name"].startswith("pos") and not c["moving"]
        ],
    }
    groups.update({x["name"]: [x] for x in clips})
    metrics = {
        group: {str(wait): totals(items, wait) for wait in WAITS}
        for group, items in groups.items()
    }
    for group in groups.values():
        check(len({totals(group, w)["alerts"] for w in WAITS}) == 1)
    return freeze(
        out / "summary.json",
        dict(
            packet=packet,
            metrics=metrics,
            excluded=sum(len(c["excluded"]) for c in clips),
            field_evidence=False,
            acceptance=False,
            incident_count=None,
            dispatch_seconds=None,
            controlled_capture=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "previous", "out"):
        parser.add_argument(name, type=Path)
    print(run(**vars(parser.parse_args())))
