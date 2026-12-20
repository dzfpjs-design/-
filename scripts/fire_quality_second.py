"""One high-quality lookup at the same exposure. Keep every original alarm untouched."""
from collections import Counter
from pathlib import Path
import sys

from generic_agents.fire_video_quality import second_index, supported
from generic_agents.smoke_detector import _broad
from generic_agents.smoke_sequence import _aligned
from scripts import fire_quality_compare as study


def review(batches, times, low, high):
    primary = study.replay(batches, times, low, high, "standard")
    cost = dict(lookups=0, extra_bytes=0, broad_lookups=0, crossed=0,
                candidates=0, candidate_bytes=0, broad_candidates=0, repeats=0,
                neighbor_overlaps=0, after_alarm=0)
    prompts = []
    previous, seen = None, set()
    for indices, broken in batches:
        if broken:
            previous = None
            seen.clear()
            continue
        selected = second_index([low[i] for i in indices])
        if selected is None:
            previous = None
            continue
        i = indices[selected]
        standard, detail = low[i], high[i]
        cost["lookups"] += 1
        cost["extra_bytes"] += detail["bytes"]
        cost["broad_lookups"] += int(_broad(standard["box"]))
        cost["crossed"] += int(detail["primary"] >= .5)
        if not supported(standard, detail):
            previous = None
            continue
        # Report both diagnostics. A nearby matching box may be a moving plume,
        # so overlap by itself does not mean an exact duplicate.
        stamp, ready = round(times[i]*1000), round(times[indices[-1]]*1000)
        broad = _broad(standard["box"]) or _broad(detail["box"])
        repeated = detail["jpeg"] in seen
        neighbor = previous is not None and _aligned(previous, detail["box"], .5)
        cost["candidates"] += 1
        cost["candidate_bytes"] += detail["bytes"]
        cost["broad_candidates"] += broad
        cost["repeats"] += repeated
        cost["neighbor_overlaps"] += neighbor
        cost["after_alarm"] += primary["first_ms"] is not None and stamp > primary["first_ms"]
        prompts.append(dict(frame=i, at_ms=stamp, batch_end_ms=ready, broad=broad,
                            repeated=repeated, neighbor=neighbor, low=standard["primary"], high=detail["primary"]))
        previous = detail["box"]
        seen.add(detail["jpeg"])
    return dict(standard=primary, cost=cost, prompts=prompts)


def trials(pts, scale, low, high):
    times = [(tick-pts[0])*scale for tick in pts]
    runs = []
    for phase, head, _, groups, _ in study.schedules(low, pts, scale):
        batches = list(study.sections(groups, times))
        runs.append(dict(phase=phase, head=head, **review(batches, times, low, high)))
    return runs


def summarize(cases):
    primary = study.summarize(cases, "standard")
    cost = Counter()
    extra, compact, before = Counter(), Counter(), Counter()
    changes, delays = set(), []
    candidate_frames = set()
    candidate_runs = 0
    for name, runs in cases.items():
        for run in runs:
            cost.update(run["cost"])
            prompts = run["prompts"]
            if not prompts:
                continue
            candidate_runs += 1
            candidate_frames.update((name, p["frame"]) for p in prompts)
            original, candidate = run["standard"], prompts[0]
            if original["first_ms"] is None:
                extra[name] += 1
                changes.add((name, run["phase"]))
                if any(not p["broad"] for p in prompts):
                    compact[name] += 1
            elif candidate["at_ms"] < original["first_ms"]:
                before[name] += 1
                delays.append(original["batch_end_ms"]-candidate["batch_end_ms"])
    # No machine or transmission time is included in batch-end differences.
    return dict(standard=primary, review=cost, candidate_runs=candidate_runs,
                distinct_candidate_frames=len(candidate_frames),
                extra_clips=sorted(set(extra)-set(primary["alarm_clips"])),
                extra_phases=sorted(changes), extra_runs=extra, extra_compact_runs=compact,
                earlier_runs=before, earlier_batch_end_range_ms=[min(delays), max(delays)] if delays else [])


def compare(root, old, high):
    cases = {}
    used = 0
    for name, pts, scale, low, detail in study.inputs(root, old, high):
        used += len(pts)
        cases[name] = trials(pts, scale, low, detail)
        study.require(cases[name][0]["phase"] == cases[name][0]["head"] == 0)
    study.require(used == 16674)
    fixed = {k: v[0] for k, v in cases.items()}
    summary = {}
    for category in ("pos", "neg"):
        subset = {k: v for k, v in cases.items() if k.startswith(category)}
        summary[category] = dict(fixed=summarize({k: [fixed[k]] for k in subset}), all=summarize(subset))
    return dict(summary=summary, fixed=fixed, runs=cases, frames=used,
                inputs=[study.MANIFEST, study.STANDARD, study.DETAIL], changes_alarms=False,
                field_evidence=False, acceptance=False, deploy=False, onset_known=False)


if __name__ == "__main__":
    source_root, standard_root, detail_root, output = map(Path, sys.argv[1:])
    print(study.save(output, compare(source_root, standard_root, detail_root)))
