"""Causal second look at a weak plume; does not control a camera or suppress primary alarms."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path

import cv2

from generic_agents import smoke_fixed_view as fixed
from generic_agents.smoke_detector import _decode
from generic_agents.smoke_sequence import SmokeFrame
from scripts import (
    fire_still_assess as assess,
    fire_still_cost as cost,
    fire_horizon_compare as compare,
)
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze

FOUR = "8b5ed22e676f40799044cf398e892121b4733b221beedc541b10c6c4e1b242a6"


def arms(folder):
    report = json.loads(read(folder / "四组比较.json", FOUR))
    out = {}
    for name, metric in report["metrics"].items():
        record = json.loads(read(folder / (name + ".json"), metric["pin"]))
        check(
            record["arm"] == name
            and record["features"] == compare.REPLAY
            and not record["field_evidence"]
            and not record["acceptance"]
        )
        out[name] = record["predictions"]
    return out


def leading(item):
    high = item["strict"]
    if high:
        return high
    candidate = item["agreement"]
    return candidate if candidate and assess.pair.area(candidate) < 0.15 else None


def recheck(frames, reader):
    """At most one pending frame per view. The decision belongs to the later exposure."""
    pending = None
    previous = None
    output = []
    for frame in frames:
        tick = frame["stamp"]
        check(previous is None or previous < tick)
        previous = tick
        strong = frame["strong"]
        box = frame["weak"]
        hit = strong
        reason = "direct" if strong else "idle"
        disposition = None
        asked = False
        if pending:
            gap = tick - pending["stamp"]
            if frame["view"] != pending["view"] or gap > 60:
                disposition = "expired"
            elif not box:
                disposition = "not_repeated"
            elif not fixed.comparable_views(reader(frame), [reader(pending)]):
                disposition = "not_comparable"
            elif not (pending["localized"] or frame["localized"]):
                disposition = "no_localization"
            elif not 0.40 <= assess.pair.iou(box, pending["weak"]) < 0.90:
                disposition = "outside_motion_range"
            else:
                disposition = "supported"
                if not strong:
                    reason = "repeat"
                    hit = box
        if not hit and box and not frame["current"]:
            asked = True
            reason = "look_again"
        output.append(
            dict(
                key=frame["key"],
                stamp=tick,
                box=hit,
                reason=reason,
                requested=asked,
                earlier=pending["key"] if pending else None,
                disposition=disposition,
                base=frame["current"],
            )
        )
        pending = frame if asked else None
    return output


def summarize(rows):
    status = Counter(r["disposition"] for r in rows if r["disposition"])
    asked = sum(r["requested"] for r in rows)
    return dict(
        requests=asked,
        next_exposure=dict(status),
        without_next=asked - sum(status.values()),
        direct=sum(r["reason"] == "direct" for r in rows),
        repeats=sum(r["reason"] == "repeat" for r in rows),
    )


def run(root, previous, older, folder):
    cv2.setNumThreads(1)
    old = older / "同日起点复测"
    forecasts = arms(folder)
    primary = forecasts["new_limit"]
    weak = forecasts["new_background"]
    plan = json.loads(
        read(previous / "切换视野/plan.json", assess.replay.features.RESET)
    )
    sources = assess.replay.inputs(root, previous)
    names = {
        k: filename
        for split in ("reset", "watch", "clear")
        for k, filename in sources[split].items()
    }
    check(len(names) == 3088)

    @lru_cache(maxsize=3)
    def decode(view, key, tick):
        raw = read(root / names[key], key)
        obs = SmokeFrame(
            "research", view, view, key, datetime.fromtimestamp(tick, timezone.utc), 0.0
        )
        return fixed.camera_view(obs, _decode(raw))

    def inspect(frame):
        return decode(frame["view"], frame["key"], frame["stamp"])

    def row(view, h, tick, current):
        strong = primary[h]["strict"]
        proposal = weak[h]
        return dict(
            view=view,
            key=h,
            stamp=tick,
            current=current,
            strong=strong,
            localized=bool(proposal["strict"]),
            weak=leading(proposal),
        )

    reset = previous / "切换视野"
    catalog = json.loads(read(reset / "restart.json", assess.REVIEW))
    index = json.loads(read(reset / "index.json", catalog["index"]))
    result = {}
    for seq in plan["inputs"]:
        view = seq["id"]
        packets = json.loads((reset / (view + ".json")).read_bytes())["rows"]
        check(assess.digest(packets) == index["views"][view])
        check(
            seq["sha256"] == [f["sha256"] for f in packets]
            and seq["epochs"] == [f["epoch"] for f in packets]
        )
        frames = [
            row(view, x["sha256"], x["epoch"], bool(x["temporal"]["box"]))
            for x in packets
        ]
        result[view] = recheck(frames, inspect)
    parts, _ = assess.choices(old)
    daily = cost.observations(root, old, parts)
    watch = []
    for group in sorted(set(o["group"] for o in daily)):
        day = sorted(
            [o for o in daily if o["group"] == group], key=lambda o: o["stamp"]
        )
        watch.extend(
            recheck([row(group, o["key"], o["stamp"], o["base"]) for o in day], inspect)
        )
    cold = [r for series in result.values() for r in series]
    check(len(cold) == 208 and len(watch) == 2880)
    check(set(names) == {r["key"] for r in cold + watch})
    token = freeze(
        folder / "复看记录.json",
        dict(
            inputs=FOUR,
            fixed=sha256(Path(fixed.__file__).read_bytes()).hexdigest(),
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            rows=result,
            days=watch,
            field_evidence=False,
            acceptance=False,
        ),
    )
    # Reuse existing score logic. Only the strict supplementary arm changes.
    actions = {r["key"]: dict(primary[r["key"]], strict=r["box"]) for r in cold + watch}
    metrics, groups = assess.windows(root, previous, actions)
    burden, added = compare.timeline(daily, actions)
    check(burden["existing"] == dict(frames=53, added=0, periods=9, new_periods=0))
    slices = {}
    for label, groupset in (
        ("smoke", [g for g in groups if not g["control"]]),
        ("control", [g for g in groups if g["control"]]),
    ):
        slices[label] = summarize([r for g in groupset for r in result[g["id"]]])
    slices["days"] = summarize(watch)
    return freeze(
        folder / "复看评估.json",
        dict(
            source=token,
            metrics={
                k: dict(
                    units=v["units"],
                    arms={
                        a: v["arms"][a]
                        for a in ("strict", "plus_strict", "any_with_strict")
                    },
                )
                for k, v in metrics.items()
            },
            counts=slices,
            baseline=burden["existing"],
            candidate=burden["strict"],
            added=added,
            field_evidence=False,
            acceptance=False,
            controlled_capture=False,
            alerts_sent=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for item in ("root", "previous", "older", "folder"):
        cli.add_argument(item, type=Path)
    print(run(**vars(cli.parse_args())))
