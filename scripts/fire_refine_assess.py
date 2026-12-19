"""Join frozen predictions to development annotations. Never create a field event."""

from pathlib import Path
import argparse
import math

from scripts import fire_site_report as report
from scripts.fire_micro_assess import external
from scripts.fire_micro_replay import read
from scripts.fire_refine_data import proposals, references, code, RUNS, require
from scripts.fire_refine_fit import MODES, calibrate
from scripts.fire_refine_metrics import evaluate, _located
from scripts.fire_refine_model import choices
from scripts.fire_refine_replay import EXTRA, SPLITS, selection

STRATEGIES = ("fixed", "order", "joint")
METHODS = ["history", *[k + "_" + s for k in MODES for s in STRATEGIES]]


def validate(peaks, scores):
    original = peaks["peaks"] if peaks else []
    for p, v in zip(original, scores, strict=True):
        require(p["box"] == v["original"] and p["score"] == v["source"])
        require(math.isfinite(v["score"]) and 0 <= v["score"] <= 1)
        x, y, r, b = v["box"]
        require(0 <= x < r <= 1 and 0 <= y < b <= 1)


def combine(base, preds, threshold, limits, modes=MODES):
    free = base["good"] and not (base["alarm"] or base["cue"] or base["follow"])
    result = {}
    for mode in modes:
        options = choices(preds[mode], threshold, limits[mode])
        original = report.compact(options["original"]) if free else None
        entry = dict(
            total=base["cue"] or original, extra=original, ready=bool(preds[mode])
        )
        if "history" in result:
            require(result["history"] == entry)
        result["history"] = entry
        for action in STRATEGIES:
            extra = report.compact(options[action]) if free else None
            if action != "joint":
                # Keep exactly the frames shown by the frozen history arm. A
                # rejected oversized refinement cannot erase the previous cue.
                extra = (extra or original) if original else None
            result[mode + "_" + action] = dict(
                total=base["cue"] or extra, extra=extra, ready=entry["ready"]
            )
    return result


def ingest(archive, out, pin, device, groups):
    dest = out / ("replay-" + device)
    table = read(dest, "index", pin)
    spec = read(dest, "protocol", table["protocol"])
    _, idx, inputs = references(archive, device)
    require(
        spec
        == dict(
            device=device,
            selected=spec["selected"],
            extra=EXTRA,
            inputs=inputs,
            source=RUNS[device],
            scripts=code("fire_refine_replay"),
        )
    )
    config = selection(out, spec["selected"])
    threshold = config["threshold"]
    require(threshold == idx["limits"]["history"])
    scores = {}
    for name in SPLITS:
        data = read(dest, name, table["results"][name])
        require(data["protocol"] == table["protocol"] and data["split"] == name)
        require([r["watch"] for r in groups[name][1]] == data["watches"])
        peaks = proposals(archive, device, name)
        require(len(peaks) == len(data["watches"]))
        for mode in MODES:
            for p, entries in zip(peaks, data["outputs"][mode], strict=True):
                validate(p, entries)
        scores[name] = data["outputs"]
    return scores, config, spec["selected"]


def score(groups, scores, config, labels, prior, previous):
    threshold = config["threshold"]
    limits = {k: config["results"][k]["choice"]["limit"] for k in MODES}
    valid = {
        mode: calibrate(labels["valid"], scores["valid"][mode], threshold)
        for mode in MODES
    }
    other, ext = external(prior)
    records = {}
    marks = labels["timeline"]
    zero = report.earliest(marks)
    for name in ("timeline", "days", "additional"):
        rows = groups[name][1]
        bases = (
            ext
            if name == "additional"
            else report.original(previous / "compression", name, rows)
        )
        result = []
        for i, (source, base) in enumerate(zip(rows, bases, strict=True)):
            require(source["watch"] == base["sha"])
            entry = dict(
                group=source["group"],
                stamp=source["stamp"],
                boxes=[],
                current=base["cue"],
                alarm=base["alarm"],
                follow=base["follow"],
                before=False,
                **combine(
                    base, {k: scores[name][k][i] for k in MODES}, threshold, limits
                ),
            )
            if name == "timeline":
                label = marks[i]
                require(
                    all(source[k] == label[k] for k in ("group", "stamp", "digest"))
                )
                lag = label["stamp"] - zero[label["event"]]
                entry.update(
                    event=label["event"],
                    lag=lag,
                    before=lag <= -300 and not label["box"],
                    boxes=[label["box"]]
                    if label["box"] and label["box_status"] == "annotated"
                    else [],
                )
            if name == "additional":
                label = other[i]
                require(
                    source["stamp"] == label["elapsed_s"]
                    and source["group"] == label["group"]
                    and source["digest"] == label["digest"]
                )
                entry["boxes"] = label["boxes"]
            result.append(entry)
        records[name] = result
    return records, valid


def compare(left, right, methods=METHODS):
    report_data = {}
    for key in methods:
        swaps = shifts = shown = 0
        for name in left:
            for a, b in zip(left[name], right[name], strict=True):
                x, y = a[key], b[key]
                require(x["ready"] == y["ready"])
                swaps += int(bool(x["extra"]) != bool(y["extra"]))
                if x["extra"] and y["extra"]:
                    shifts += int(report.overlap(x["extra"], y["extra"]) < 0.999)
                shown += int(bool(x["extra"]))
        report_data[key] = dict(shown=shown, swaps=swaps, shifts=shifts)
    return report_data


def exchanges(timeline, methods=METHODS[1:]):
    """A net gain can hide a missed incident. Compare identical frames and also unique events."""
    changes = {}
    for key in methods:

        def compare_row(row, arm):
            return _located(row[arm]["total"], row["boxes"])

        marked = [r for r in timeline if r["boxes"]]

        def correct(arm):
            return {i for i, r in enumerate(marked) if compare_row(r, arm)}

        old = correct("history")
        new = correct(key)

        def event_set(indices):
            return {marked[i]["event"] for i in indices if 0 <= marked[i]["lag"] <= 60}

        prior = event_set(old)
        after = event_set(new)
        changes[key] = dict(
            gained=len(new - old),
            lost=len(old - new),
            kept=len(new & old),
            gained_events=len(after - prior),
            lost_events=len(prior - after),
            kept_events=len(prior & after),
        )
    return changes


SUPPLEMENTS = [m + "_fill" for m in MODES]


def supplement(row, modes=MODES):
    """Post-hoc comparison only. Respect both the current screen and the history arm."""
    for mode in modes:
        base = row["history"]
        possible = row[mode + "_joint"]
        require(base["ready"] == possible["ready"])
        keep = bool(base["total"] or row["current"] or row["alarm"] or row["follow"])
        row[mode + "_fill"] = dict(base if keep else possible)


def supplemental(records):
    for rows in records.values():
        for row in rows:
            supplement(row)
    return dict(
        counts=evaluate(records, SUPPLEMENTS),
        pairs=exchanges(records["timeline"], SUPPLEMENTS),
    )


def run(root, encoded, prior, previous, archive, out, mps, cpu):
    groups = report.datasets(root, encoded)
    groups["additional"] = prior / "comparison", report.extra(prior, groups)
    first, plan, ident = ingest(archive, out, mps, "mps", groups)
    second, other, key = ingest(archive, out, cpu, "cpu", groups)
    require(key == ident and plan == other)
    labels = report.source(root)
    results, check = score(groups, first, plan, labels, prior, previous)
    reference, recheck = score(groups, second, plan, labels, prior, previous)
    for mode in MODES:
        choice = plan["results"][mode]["choice"]
        require(all(choice[k] == v for k, v in check[mode].items()))
    details = dict(
        mps=mps,
        cpu=cpu,
        selected=ident,
        validation=check,
        cpu_validation=recheck,
        measurements=evaluate(results, METHODS),
        other=evaluate(reference, METHODS),
        differences=compare(results, reference),
        external=report.TRUTH,
        baseline=report.RESULT,
        current=report.CURRENT,
    )
    pin = report.seal(out / "results.json", details)
    report.seal(
        out / "changes.json",
        dict(
            result=pin,
            mps=exchanges(results["timeline"]),
            cpu=exchanges(reference["timeline"]),
        ),
    )
    posthoc = supplemental(results)
    crosscheck = supplemental(reference)
    report.seal(
        out / "supplement.json",
        dict(
            source=pin,
            exploratory=True,
            mps=posthoc,
            cpu=crosscheck,
            differences=compare(results, reference, SUPPLEMENTS),
        ),
    )
    return pin, results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "encoded", "prior", "previous", "archive", "out"):
        parser.add_argument(key, type=Path)
    for key in ("mps", "cpu"):
        parser.add_argument("--" + key, required=True)
    print(run(**vars(parser.parse_args()))[0])
