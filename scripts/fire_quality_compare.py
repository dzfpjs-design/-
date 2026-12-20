"""Paired development replays. Clip labels do not establish when smoke became visible."""
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

from generic_agents.fire_video_quality import BOOST, COOLDOWN, eligible
from scripts.fire_alert_video import MANIFEST, checked
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_stream_gaps import save
from scripts.fire_wire_compare import schedules
from scripts.fire_wire_probe import label, source

STANDARD = "abb27dbeda6b8fb9a79fded14cd7087b44f01ab0c809476115ad7cb3565af908"
DETAIL = "16fc5b86e871190cb5942e8083ee4306498b4490ac287b27afce2a93e79c7fc4"
LAGS = {"adaptive_250ms": Fraction(1, 4), "adaptive_1500ms": Fraction(3, 2)}
ARMS = ("standard", "high", *LAGS)
WINDOW, INTERVAL = Fraction(BOOST), Fraction(COOLDOWN)


def require(ok):
    if not ok:
        raise ValueError("Unpaired or changed camera archive")


def validate_frame(index, tick, row, frame, previous=None):
    require(row["frame"] == frame["index"] == index and tick == row["pts"] == frame["pts"]
            and row["jpeg"] == frame["jpeg"])
    if previous is not None:
        require(frame.get("paired") == previous["jpeg"])


def inputs(root, old, high):
    names = [label(item) for item in json.loads(checked(root/"manifest.json", MANIFEST))]
    standard = {n+"/relay": sha256((old/n/"relay/result.json").read_bytes()).hexdigest() for n in names}
    detail = json.loads(checked(high/"detail-caf8e07a004e.json", DETAIL))
    require(len(standard) == 22 and sha256(json.dumps(standard, sort_keys=True).encode()).hexdigest() == STANDARD)
    require(set(detail) == {n+"/relay90" for n in names})
    for name in names:
        meta, _, pts = source(root, name)
        pair = []
        for folder, key, pins in ((old, name+"/relay", standard), (high, name+"/relay90", detail)):
            path = folder/key
            result = json.loads(checked(path/"result.json", pins[key]))
            plan = json.loads(checked(path/"plan.json", result["plan"]))
            require(result["key"] == meta["sha256"] and plan["primary"] == PRIMARY
                    and plan["secondary"] == SECONDARY and plan["provider"] == "coreml"
                    and plan["threshold"] == .5)
            frames = json.loads(checked(path/"frames.json", plan["frames"]))
            rows = []
            for index, (tick, frame, row) in enumerate(zip(pts, frames, result["rows"], strict=True)):
                validate_frame(index, tick, row, frame, pair[0][index] if pair else None)
                if name != "pos05" or index < 36:
                    size = len(checked(path/f"{index:06}.jpg", frame["jpeg"]))
                    require(size == frame["bytes"] and 0 < size <= 1024*1024)
                    row["bytes"] = size
                rows.append(row)
            pair.append(rows)
        # Verify all receipts above but exclude burned-in annotations before sampling.
        end = 36 if name == "pos05" else len(pts)
        yield name, pts[:end], Fraction(meta["time_base"]), pair[0][:end], pair[1][:end]


def sections(groups, times):
    """Match the reader's batch cuts. A discontinuity cannot request more detail."""
    previous = None
    for group in groups:
        part, broken = [], False
        for i in group:
            if previous is not None and times[i]-previous > 2:
                if part:
                    yield part, broken
                part, broken = [], True
            part.append(i)
            previous = times[i]
        yield part, broken


def replay(batches, times, low, high, arm):
    require(arm in ARMS)
    lag = LAGS.get(arm)
    sent = None
    available = 0
    first = completed = None
    count = dict(samples=0, bytes=0, high=0, weak=0, weak_batches=0, alarms=0,
                 alarm_batches=0, batches=0, requests=0)
    for indices, broken in batches:
        if broken:
            # Drop even a request still in flight. Keep the lease-wide cooldown.
            sent = None
        rows = []
        alarm = False
        for i in indices:
            detail = arm == "high" or (sent is not None and sent < times[i] < sent+WINDOW)
            r = high[i] if detail else low[i]
            rows.append(r)
            count["samples"] += 1
            count["high"] += int(detail)
            count["bytes"] += r["bytes"]
            count["weak"] += eligible([r])
            if r["primary"] >= .5:
                alarm = True
                count["alarms"] += 1
                if first is None:
                    first, completed = times[i], times[indices[-1]]
        count["batches"] += 1
        count["alarm_batches"] += alarm
        if eligible(rows):
            count["weak_batches"] += 1
            if lag is not None and not broken:
                trigger = times[indices[-1]]+lag
                if trigger >= available:
                    sent, available = trigger, trigger+INTERVAL
                    count["requests"] += 1
    # Relative to the first source PTS, not the first sampled picture or a smoke annotation.
    return dict(count, first_ms=round(first*1000) if first is not None else None,
                batch_end_ms=round(completed*1000) if completed is not None else None)


def trials(pts, scale, low, high):
    times = [(tick-pts[0])*scale for tick in pts]
    result = []
    for phase, head, _, groups, _ in schedules(low, pts, scale):
        batches = list(sections(groups, times))
        result.append(dict(phase=phase, head=head,
                           **{arm: replay(batches, times, low, high, arm) for arm in ARMS}))
    return result


def summarize(cases, arm):
    totals = Counter()
    gains, losses, shifts = Counter(), Counter(), []
    old_clips, alarm_clips = set(), set()
    gained_phases, lost_phases = set(), set()
    for name, runs in cases.items():
        for run in runs:
            row = run[arm]
            totals["runs"] += 1
            totals.update({k: v for k, v in row.items() if not k.endswith("_ms")})
            old, new = run["standard"]["first_ms"], row["first_ms"]
            if old is not None:
                old_clips.add(name)
            if new is not None:
                totals["alarm_runs"] += 1
                alarm_clips.add(name)
                if old is None:
                    gains[name] += 1
                    gained_phases.add((name, run["phase"]))
                else:
                    shifts.append(new-old)
            elif old is not None:
                losses[name] += 1
                lost_phases.add((name, run["phase"]))
    return dict(totals, alarm_runs=totals["alarm_runs"], clips=len(cases), alarm_clips=sorted(alarm_clips),
                gained_clips=sorted(alarm_clips-old_clips), lost_clips=sorted(old_clips-alarm_clips),
                gained_phases=sorted(gained_phases), lost_phases=sorted(lost_phases),
                gained_runs=gains, lost_runs=losses, earlier=sum(s < 0 for s in shifts),
                later=sum(s > 0 for s in shifts), first_shift_range_ms=[min(shifts), max(shifts)] if shifts else [])


def compare(root, old, high):
    cases = {}
    used = 0
    for name, pts, scale, low, detail in inputs(root, old, high):
        used += len(pts)
        cases[name] = trials(pts, scale, low, detail)
        require(cases[name][0]["head"] == cases[name][0]["phase"] == 0)
    require(used == 16674)
    fixed = {k: v[0] for k, v in cases.items()}
    summary = {}
    for category in ("pos", "neg"):
        subset = {k: v for k, v in cases.items() if k.startswith(category)}
        summary[category] = {
            "fixed": {arm: summarize({k: [fixed[k]] for k in subset}, arm) for arm in ARMS},
            "all": {arm: summarize(subset, arm) for arm in ARMS},
        }
    return dict(summary=summary, fixed=fixed, runs=cases, frames=used,
                inputs=[MANIFEST, STANDARD, DETAIL], boost_seconds=BOOST, cooldown_seconds=COOLDOWN,
                field_evidence=False, acceptance=False, deploy=False, onset_known=False)


if __name__ == "__main__":
    source_root, standard_root, detail_root, output = map(Path, sys.argv[1:])
    print(save(output, compare(source_root, standard_root, detail_root)))
