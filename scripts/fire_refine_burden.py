"""Measure extra camera review work on archival controls, without false-alarm claims."""

from collections import Counter
from pathlib import Path
import argparse

from scripts.fire_refine_assess import combine, supplement, compare
from scripts.fire_refine_metrics import _burden
from scripts.fire_refine_control import ARCHIVE, PRIMARY, SECONDARY, COUNTS, source
from scripts.fire_refine_stream import (
    SELECTED,
    BASE,
    read,
    selection,
    check_rows,
    code,
    spans,
    seal,
    require,
)

INPUTS = "7056dd2909390d14e291640cb9bd65206c2736ce011785b6d14efc314c61fbe3"
VARIANTS = ("history", "monitor_joint", "monitor_fill")


def align(row, frame, baseline, threshold, local):
    require(
        frame["watch"] == row["watch"] == baseline["sha"]
        and frame["stamp"] == row["stamp"]
    )
    available = frame["state"] == "ok"
    require(
        available == bool(frame["scores"])
        and frame["state"] in {"ok", "history", "alignment"}
    )
    require(all(0 < row["stamp"] - t <= 420 for t in frame["prior"]))
    if available:
        require(len(frame["prior"]) == 3 and len(frame["scores"]) == 2)
    packed = dict(
        group=row["group"],
        stamp=row["stamp"],
        alarm=baseline["alarm"],
        current=baseline["cue"],
        follow=baseline["follow"],
        state=frame["state"],
        good=baseline["good"],
    )
    packed.update(
        combine(
            baseline,
            {"monitor": frame["scores"]},
            threshold,
            {"monitor": local},
            modes=("monitor",),
        )
    )
    supplement(packed, modes=("monitor",))
    return packed


def measure(archive, out, device, reference, prediction):
    path = out / "controls"
    manifest = read(path, "inputs", INPUTS)
    require(manifest["source"] == ARCHIVE)
    base = read(path, "base", reference)
    expected = read(path / device, "predictions", prediction)
    locked = read(path / device, "policy", expected["policy"])
    require(
        locked
        == dict(
            device=device,
            base=BASE,
            selection=SELECTED,
            code=code("fire_refine_control", "fire_refine_stream"),
        )
    )
    config = selection(out, SELECTED)
    limit = config["results"]["monitor"]["choice"]["limit"]
    readings = {}
    counts = {}
    seen = set()
    pictures = set()
    for key in COUNTS:
        where = path / key
        pin = manifest["parts"][key]
        plan = read(where, "index", pin)
        original = read(where, "baseline", base[key])
        active = read(path / device, key, expected["parts"][key])
        rows = plan["sequence"]
        require(
            plan["archive"] == ARCHIVE
            and active["input"] == original["input"] == pin
            and original["models"] == [PRIMARY, SECONDARY]
            and active["policy"] == expected["policy"]
            and active["key"] == key
            and active["control"] == spans(rows)
        )
        check_rows(rows, archive[key], seen, pictures)
        verify_clock(rows, active["rows"])
        results = [
            align(r, f, b, config["threshold"], limit)
            for r, f, b in zip(rows, active["rows"], original["values"], strict=True)
        ]
        readings[key] = results
        counts[key] = summarize(results)
    counts["all"] = combined(readings)
    return readings, counts


def combined(readings):
    # Each control is one camera sequence. Never merge runs across slices
    # with ambiguous group keys, even if their timestamps are adjacent.
    groups = set()
    for rows in readings.values():
        identities = {r["group"] for r in rows}
        require(len(identities) == 1 and not groups.intersection(identities))
        groups.update(identities)
    return summarize([r for part in readings.values() for r in part])


def verify_clock(rows, frames):
    from scripts.fire_site_data import history

    recent = []
    for row, frame in zip(rows, frames, strict=True):
        if recent and (
            row["stamp"] - recent[-1][0] > 150 or row["size"] != recent[-1][1]
        ):
            recent.clear()
        clocks = [v[0] for v in history(recent, row["stamp"])]
        require(
            clocks == frame["prior"] and (not clocks) == (frame["state"] == "history")
        )
        recent.append((row["stamp"], row["size"]))
        recent = recent[-8:]


def summarize(rows):
    info = _burden(rows, VARIANTS)
    info.update(
        states=dict(Counter(row["state"] for row in rows)),
        existing_positions=sum(bool(row["current"]) for row in rows),
        no_detail=sum(not r["good"] for r in rows),
        positions_on_existing_work=sum(
            bool(r["current"]) and bool(r["alarm"] or r["follow"]) for r in rows
        ),
    )
    for row in rows:
        require(
            not any(
                row[v]["extra"]
                and (row["alarm"] or row["follow"] or row["current"] or not row["good"])
                for v in VARIANTS
            )
        )
        require(
            not row["history"]["extra"]
            or row["history"]["extra"] == row["monitor_fill"]["extra"]
        )
    return info


def run(root, out, base, mps, cpu):
    archive = source(root)
    shown, counts = measure(archive, out, "mps", base, mps)
    others, check = measure(archive, out, "cpu", base, cpu)
    return seal(
        out / "controls" / "report.json",
        dict(
            acceptance=False,
            field_evidence=False,
            false_alarms=None,
            inputs=INPUTS,
            base=base,
            selection=SELECTED,
            forecasts=[mps, cpu],
            mps=counts,
            cpu=check,
            comparison=compare(shown, others, VARIANTS),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    for k in ("base", "mps", "cpu"):
        parser.add_argument("--" + k, required=True)
    print(run(**vars(parser.parse_args())))
