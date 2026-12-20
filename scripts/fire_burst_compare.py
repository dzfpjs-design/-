"""Offline controls for corroborating additional smoke leads. Never suppress an alert."""

import argparse
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from statistics import median

from generic_agents.smoke_sequence import _aligned
from scripts import fire_smoke_agreement as ag
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_projectx_clock import read

PINS = {
    "video": (
        "ae2aed7ea49b2aff640a2d97ba26383871053a1e4f369de3d5b79290b4b10d9a",
        "3ce4776093e5fb0e8ebb08c66eb8b363a8ce715b7b530cbca96db4af04a67246",
    ),
    "fog": (
        "e2b7d87cca35857f36089678edaafdb58748c5fdb8a4998280f35dcf7b4f0c56",
        "f9c52a7ef36e8408c571445a38feb4956683ace65c99478fa7edefb1b8a465ff",
    ),
    "prior": "35b9fe49ef2a292dd013a79f6faf6a92842d39e456e46227023f5857b8a9ba40",
}
MOVING = {"pos01", "pos04", "pos09", "pos10", "pos11", "pos12", "pos13"}
ARMS = ("original", "score", "same_area", "recent", "sustained")


def decide(series, *, timed, gap=None):
    """Two previous samples vs 2–30 seconds. Only new, same-location corroborations count."""
    seen = set()
    history = []
    previous = None
    for i, row in enumerate(series):
        scene = row["scene"]
        check(row["repeat"] == (scene in seen))
        seen.add(scene)
        now = row["media"] if timed else None
        if i:
            check(
                row["frame"] > previous["frame"]
                and (not timed or now > previous["media"])
            )
        if not i or not row["stable"] or (gap and now - previous["media"] > gap):
            history.clear()
        previous = row
        outputs = ag.choose(row)
        original = outputs["original"]
        box = outputs["same_area"] if not original and not row["repeat"] else None
        # Drop old entries even when the current frame is not a candidate.
        history = [
            (j, t, b) for j, t, b in history if i - j <= 2 or (timed and now - t <= 30)
        ]
        supporting = [
            (j, t)
            for j, t, b in history
            if box and ag.compact(b) and _aligned(box, b, 0.5)
        ]
        outputs["recent"] = original or (
            box if any(i - j <= 2 for j, _ in supporting) else None
        )
        if timed:
            outputs["sustained"] = original or (
                box if any(2 <= now - t <= 30 for _, t in supporting) else None
            )
        if box:
            history.append((i, now, box))
        yield outputs


def source(row):
    top = row["expert"]
    check(row["alarm"] == (row["primary"] >= 0.5) and (not row["alarm"] or row["box"]))
    eligible = not row["alarm"] and ag.weak(row["primary"], row["secondary"])
    check(eligible == (row["ms"] is not None) and (eligible or not top))
    return dict(
        row,
        pbox=row["box"],
        sbox=row["secondary_box"],
        base=row["box"] if row["alarm"] else None,
        expert=top[1] if top and top[0] >= 0.5 else None,
    )


def outcome_pin(groups):
    # Cold start and scheduling change the time per inference, never the
    # scores, frame order, timestamps, boxes, image IDs or scene boundaries.
    return digest(
        {
            name: [{k: v for k, v in r.items() if k != "ms"} for r in rows]
            for name, rows in groups.items()
        }
    )


def read_groups(out, kind):
    folder = out / kind
    index_path = folder / "index.json"
    check(index_path.is_file() and not index_path.is_symlink())
    raw_pin = sha256(index_path.read_bytes()).hexdigest()
    index = read(index_path, raw_pin)
    plan_pin, expected = PINS[kind]
    check(index["recipe"] == plan_pin)
    plan = read(folder / "plan.json", index["recipe"])
    check(
        plan["inputs"] == kind
        and plan["acceptance"] is False
        and plan["field_evidence"] is False
    )
    scripts = Path(__file__).resolve().parent
    check(
        sha256((scripts / "fire_burst_replay.py").read_bytes()).hexdigest()
        == plan["policy"]
    )
    for module, pin in plan["source"].items():
        category, name = module.split(".")
        parent = {
            "scripts": scripts,
            "generic_agents": scripts.parent / "src" / "generic_agents",
        }[category]
        check(
            sha256((parent / (name + ".py")).read_bytes()).hexdigest() == pin,
            "Replay source changed",
        )
    groups = {}
    inputs = {}
    for name, pin in index["groups"].items():
        check(name.isalnum())
        record = read(folder / (name + ".json"), pin)
        check(record["name"] == name and record["recipe"] == index["recipe"])
        inputs[name] = record["rows"]
    check(outcome_pin(inputs) == expected, "Replay outputs changed")
    for name, rows in inputs.items():
        check(
            all(
                r["ms"] is None
                or (
                    type(r["ms"]) in (int, float) and isfinite(r["ms"]) and r["ms"] >= 0
                )
                for r in rows
            )
        )
        items = [source(row) for row in rows]
        timed = kind == "video"
        groups[name] = [
            dict(row, decisions=choices)
            for row, choices in zip(
                items, decide(items, timed=timed, gap=1 if timed else None), strict=True
            )
        ]
    return groups, raw_pin


def burden(groups):
    rows = [r for items in groups.values() for r in items]
    costs = sorted({r["jpeg"]: r["ms"] for r in rows if r["ms"] is not None}.values())
    report = dict(
        sequences=len(groups),
        frames=len(rows),
        alarm=sum(r["alarm"] for r in rows),
        weak=sum(r["ms"] is not None for r in rows),
        repeats=sum(r["repeat"] for r in rows),
        transitions=sum(not r["stable"] for r in rows) - len(groups),
        runs=len(costs),
        median_ms=round(median(costs), 2) if costs else None,
        p95_ms=costs[ceil(0.95 * len(costs)) - 1] if costs else None,
    )
    fog = "good" in rows[0]
    if fog:
        report.update(
            {k: sum(r[k] for r in rows) for k in ("good", "existing", "follow")}
        )
        report["existing_weak"] = sum(r["weak"] for r in rows)
        report["low_detail_alarm"] = sum(not r["good"] and r["alarm"] for r in rows)
    for arm in rows[0]["decisions"]:

        def hit(r):
            return bool(r["decisions"][arm])

        check(all(not r["alarm"] or r["decisions"][arm] == r["box"] for r in rows))
        additional = [r for r in rows if hit(r) and not r["alarm"]]
        applies = {
            name: next((r["frame"] for r in items if hit(r)), None)
            for name, items in groups.items()
        }
        baseline = {
            name: next((r["frame"] for r in items if r["alarm"]), None)
            for name, items in groups.items()
        }
        score = dict(
            touched=sum(v is not None for v in applies.values()),
            first=applies,
            extra=len(additional),
            earlier=sum(
                baseline[n] is not None and t < baseline[n] for n, t in applies.items()
            ),
            added_sequences=sum(
                t is not None and baseline[n] is None for n, t in applies.items()
            ),
        )
        if fog:
            score["beyond_existing"] = sum(not r["existing"] for r in additional)
            score["low_detail"] = sum(not r["good"] for r in additional)
            score["good_beyond_existing"] = sum(
                r["good"] and not r["existing"] for r in additional
            )
        report[arm] = score
    return report


def france(root, prior, previous):
    from generic_agents import smoke_fixed_view as view, smoke_detector as detector
    from scripts import fire_opening_overlap as dates

    earlier = read(previous / "同图对照.json", PINS["prior"])
    raw = list(ag.rows(root, prior))
    cache = previous / "补框"
    for name in ["plan", "index", *(f"{i:04d}" for i in range(79))]:
        path = cache / (name + ".json")
        check(not path.is_symlink() and path.is_file())
    check(len(ag.targets(raw)) == 79 and digest(ag.recover(raw, cache)) == ag.RECOVERED)
    check(
        digest(
            [
                {k: v for k, v in row.items() if k not in ("path", "outputs", "file")}
                for row in raw
            ]
        )
        == earlier["source"]
    )
    items = {r["key"]: r for r in raw if r["part"] == "france"}
    check(len(items) == 584)
    folder = prior / "法国"
    views = ag.opening.french_views(folder, items)
    inventory = dates.french.read(folder, "inventory", dates.french.INVENTORY)
    _, remaining = dates.overlap(inventory["groups"], dates.previous(root))
    check(len(views) == 92 and len(remaining) == 16)
    for group in views:
        last = None
        seen = set()
        series = group["points"]
        for i, p in enumerate(series):
            binary = p["path"].read_bytes()
            check(sha256(binary).hexdigest() == p["key"])
            current = view.CameraView(
                observation=None, details=(), **view.landmarks(detector._decode(binary))
            )
            scene = current.pixels_sha256
            p.update(
                scene=scene,
                repeat=scene in seen,
                frame=i,
                media=p["offset"],
                stable=last is not None and bool(view.same_background(current, last)),
            )
            seen.add(scene)
            last = current
        for p, result in zip(series, decide(series, timed=True, gap=30), strict=True):
            p["decisions"] = {
                k: dict(response=bool(box), box=box) for k, box in result.items()
            }

    def evaluate(subset):
        report = {}
        for arm in ARMS:
            scores = [ag.opening.evaluate(group["points"], arm) for group in subset]
            report[arm] = dict(
                views=len(scores),
                precise=sum(s["precise"] is not None for s in scores),
                **{
                    k: sum(s[k] for s in scores)
                    for k in ("initial", "no_prior", "pre", "pre_count", "matched")
                },
            )
        return report

    subset = [g for g in views if g["key"] in remaining]
    check(len(subset) == len(remaining))
    return dict(all=evaluate(views), other_dates=evaluate(subset))


def run(root, prior, previous, out):
    result = dict(
        acceptance=False,
        field_evidence=False,
        inputs={"prior": PINS["prior"]},
        outcomes={k: PINS[k] for k in ("video", "fog")},
        code=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    for kind in ("video", "fog"):
        groups, result["inputs"][kind] = read_groups(out, kind)
        for key in ("pos", "neg") if kind == "video" else ("fog", "clear"):
            selected = {n: items for n, items in groups.items() if n.startswith(key)}
            result[key] = burden(selected)
            if key == "pos":
                for status in (True, False):
                    result["moving" if status else "other"] = burden(
                        {n: v for n, v in selected.items() if (n in MOVING) == status}
                    )
    result["france"] = france(root, prior, previous)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "prior", "previous", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = run(**vars(args))
    print(freeze(args.out / "复测核对.json", result))
