"""Review opportunities before the first main detection in previously open FIRESENSE video.

Uses the pinned scores, source times and exact scored images. Never emits alerts.
Independent sampling starts and transcodes are sensitivity checks, not events.
"""
import argparse
from collections import Counter
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from generic_agents.smoke_detector import _broad
from generic_agents.smoke_sequence import _aligned, _box, _unit
from scripts.fire_alert_video import checked, save
from scripts.fire_wire_compare import POLICY as SAMPLING, offsets

END = {"pos05": 36}  # Exclude the first visible annotation and everything after it.
METHODS = ("repeat", "triple", "motion", "triple_motion")
RULE = dict(period_ms=250, main=.5, second=.5, iou=.40, static=.90, span=[2, 6],
            spacing=.5, percentile=90, change=10, advantage=6, end_exclusive=END)


def contrast(a, b, box):
    """Absolute, exposure-corrected changes within the proposal and its surrounding ring."""
    import numpy as np
    if a.shape != b.shape or len(a.shape) != 2 or not _box(box):
        raise ValueError("Invalid images or region")
    h, w = a.shape
    x, y, u, v = (round(c * dim) for c, dim in zip(box, (w, h, w, h), strict=True))
    dx, dy = (u - x) // 2, (v - y) // 2
    if min(dx, dy) < 4:
        return None
    lft, top = max(0, x - dx), max(0, y - dy)
    area = np.s_[top:v+dy, lft:u+dx]
    diff = b[area].astype(np.int16) - a[area].astype(np.int16)
    mask = np.zeros(diff.shape, bool)
    mask[y-top:v-top, x-lft:u-lft] = True
    if mask.all():
        return None
    residual = np.abs(diff - np.median(diff[~mask]))
    return [float(np.percentile(residual[m], RULE["percentile"])) for m in (mask, ~mask)]


def changing(levels):
    return bool(levels and levels[0] >= RULE["change"]
                and levels[0] - levels[1] >= RULE["advantage"])


def compare(rows, sequence, scale, inspect_pair):
    """Only look backwards to distinct, registered observations. Stop at a main hit."""
    scale = Fraction(scale)
    history = []
    seen = {}
    main = None
    low, high = RULE["span"]
    def gap(a, b):
        return (rows[b]["pts"] - rows[a]["pts"]) * scale

    def dual(i, region):
        primary = _box(rows[i]["box"])
        return bool(primary and _aligned(primary, region, RULE["iou"]))

    for i in sequence:
        row = rows[i]
        if row["primary"] >= RULE["main"]:
            main = i
            break
        box = _box(row["secondary_box"])
        if not box or _broad(box) or row["secondary"] < RULE["second"]:
            continue
        history = [(k, rect) for k, rect in history if gap(k, i) <= high]
        for j, prior in history:
            if gap(j, i) < low or not _aligned(prior, box, RULE["iou"]):
                continue
            match, levels = inspect_pair(j, i)
            if not match:
                continue
            pair = dict(frames=[j, i], levels=levels)
            if not _aligned(prior, box, RULE["static"]):
                seen.setdefault("repeat", pair)
            if changing(levels):
                seen.setdefault("motion", pair)
            if not (dual(i, box) and dual(j, prior)):
                continue
            for k, middle in history:
                if (min(gap(j, k), gap(k, i)) >= RULE["spacing"]
                        and _aligned(middle, box, RULE["iou"])
                        and _aligned(middle, prior, RULE["iou"]) and dual(k, middle)
                        and inspect_pair(j, k)[0] and inspect_pair(k, i)[0]):
                    triple = dict(frames=[j, k, i], levels=levels)
                    seen.setdefault("triple", triple)
                    if changing(levels):
                        seen.setdefault("triple_motion", triple)
                    break
        history.append((i, box))
    return dict(main=main, before_main=seen)


def scan(path, rows, scale):
    import cv2
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_fixed_view import camera_view, same_background

    @lru_cache(64)
    def frame(i):
        raw = checked(path / f"{i:06d}.jpg", rows[i]["jpeg"])
        pixels = _decode(raw)
        return camera_view(None, pixels), cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)

    @lru_cache(2048)
    def inspect_pair(j, i):
        a, left = frame(j)
        b, right = frame(i)
        if a.pixels_sha256 == b.pixels_sha256 or not same_background(a, b):
            return False, None
        return True, contrast(left, right, rows[i]["secondary_box"])

    phases = [compare(rows, seq, scale, inspect_pair)
              for seq in offsets([v["pts"] for v in rows], scale)]
    counts = Counter(phases=len(phases), main=sum(p["main"] is not None for p in phases))
    for phase in phases:
        for name, evidence in phase["before_main"].items():
            counts[name] += 1
            if phase["main"] is None:
                counts[name + "_alone"] += 1
            else:
                last = evidence["frames"][-1]
                lead = rows[phase["main"]]["pts"] - rows[last]["pts"]
                evidence["lead_us"] = round(1_000_000 * Fraction(scale) * lead)
    frame.cache_clear()
    return dict(frames=len(rows), phases=phases, counts=counts)


def run(folder, target):
    import cv2
    from scripts.fire_bench import PRIMARY, SECONDARY
    from scripts.fire_interval_replay import LOCKS
    from scripts.fire_wire_probe import source
    if SAMPLING["period_ms"] != RULE["period_ms"]:
        raise ValueError("Sampling period changed")
    cv2.setNumThreads(1)
    pins = {}
    for filename, pin in LOCKS.items():
        for key, value in json.loads(checked(folder / filename, pin)).items():
            if key in pins:
                raise ValueError("Duplicate clip")
            pins[key] = value
    if set(pins) != {f"{prefix}{i:02d}/{variant}" for prefix, n in (("pos", 13), ("neg", 9))
                     for i in range(1, n+1) for variant in ("source", "relay")}:
        raise ValueError("Incomplete corpus")
    clips, totals = {}, {}
    for key, pin in sorted(pins.items()):
        name, kind = key.split("/")
        entry, _, pts = source(folder.parent / "FIRESENSE", name)
        path = folder / key
        data = json.loads(checked(path / "result.json", pin))
        plan = json.loads(checked(path / "plan.json", data["plan"]))
        rows = data["rows"]
        if ((plan["primary"], plan["secondary"], plan["threshold"]) != (PRIMARY, SECONDARY, RULE["main"])
                or entry["sha256"] != data["key"] or [v["pts"] for v in rows] != pts
                or any(r["frame"] != i or not _unit(r["primary"]) or not _unit(r["secondary"])
                       for i, r in enumerate(rows))):
            raise ValueError("Model, source or timing mismatch")
        clips[key] = scan(path, rows[:END.get(name)], entry["time_base"])
        totals.setdefault(kind + "/" + name[:3], Counter()).update(clips[key]["counts"])
    print(json.dumps(totals, sort_keys=True))
    print(save(target, dict(ledgers=LOCKS, rule=RULE, clips=clips, totals=totals,
                            script=sha256(Path(__file__).read_bytes()).hexdigest(),
                            blind=False, field_evidence=False, acceptance=False)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    run(args.archive, args.target)
