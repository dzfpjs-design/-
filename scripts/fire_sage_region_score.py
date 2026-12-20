"""Paired development analysis. Never change existing operator evidence or publish weights."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_blind_compare as metrics, fire_sage_regions as regions
from scripts.fire_blind_infer import check, freeze, digest
from scripts.fire_canopy import MODELS, overlap
from scripts.fire_sage_score import LABELS

MODES = (
    "baseline",
    "raccoon-near",
    "raccoon-wide",
    "raccoon-full",
    "quokka-near",
    "quokka-wide",
    "quokka-full",
    "both-models",
    "both-scales",
)


def outputs(folder, jobs):
    index = json.loads((folder / "index.json").read_bytes())
    plan = regions.read(folder / "plan.json", index["job"])
    check(
        plan["source"] == [regions.DEVELOPMENT, regions.FRANCE]
        and plan["scales"] == regions.SCALES
        and plan["threshold"] == 0.5
        and plan["policy"] == "raccoon-near"
        and plan["models"] == {k: MODELS[k][2] for k in regions.TARGETS}
    )
    check(plan["acceptance"] is False and plan["field_evidence"] is False)
    check(
        plan["sources"]["fire_sage_regions.py"]
        == sha256(Path(regions.__file__).read_bytes()).hexdigest()
    )
    expected = sorted(jobs, key=lambda j: j.key)
    check(plan["inputs"] == [[j.key, j.tile] for j in expected])
    found = {}
    for name, h in index["groups"].items():
        check(len(name) == 64 and all(c in "0123456789abcdef" for c in name))
        value = regions.read(folder / (name + ".json"), h)
        data = value["content"]
        check(
            digest(data) == value["sha256"]
            and data["job"] == index["job"]
            and name == data["rows"][0]["key"]
        )
        for row in data["rows"]:
            key = row["key"]
            check(key not in found and row["scores"].keys() == regions.SCALES.keys())
            for preds in row["scores"].values():
                check(set(preds) == set(regions.TARGETS))
                for pred in preds.values():
                    if pred is not None:
                        check(0.001 <= pred[0] <= 1 and metrics.valid(pred[1]))
            found[key] = row
    check(
        sorted(found) == [t.key for t in expected]
        and all(found[t.key]["tile"] == t.tile for t in expected)
    )
    return digest(index), {k: v["scores"] for k, v in found.items()}


def predict(scores, mode):
    """Agreement arms keep the primary location; no best-of scoring against labels."""
    check(mode in MODES)
    if mode == "baseline" or not scores:
        return None
    if mode.startswith("both"):
        a = scores["near"]["raccoon"]
        b = (
            scores["near"]["quokka"]
            if mode == "both-models"
            else scores["wide"]["raccoon"]
        )
        if a and b and min(a[0], b[0]) >= 0.5 and overlap(a[1], b[1]) >= 0.30:
            return a[1]
        return None
    name, scale = mode.split("-")
    item = scores[scale][name]
    return item[1] if item and item[0] >= 0.5 else None


def followup(row, box):
    """Only a separate proposed review. An existing alert or location always wins."""
    previous = row["temporal"]
    if previous["response"] or not box:
        return previous
    return dict(response=True, box=box, alarm=False, category="review")


def paired(packets, labels, predictions, mode):
    combined = {}
    added = Counter()
    local = Counter()
    for key, batch in packets.items():
        new = []
        target = labels[key]
        known = target["frames"]
        first = min((t for t, v in known.items() if v[0] == "smoke"), default=None)
        history = []
        for p in batch:
            extra = predict(predictions.get(p["sha256"]), mode)
            value = followup(p, extra)
            check(value["alarm"] == p["temporal"]["alarm"])
            new.append({**p, "temporal": value})
            t = p["epoch"]
            kind, marks, h = known[t]
            check(h == p["sha256"])
            if extra and marks and t <= first + 60:
                match = metrics.match(dict(response=True, box=extra), marks)
                local.update(dict(zip(metrics.MEASURES, map(int, match), strict=True)))
            if value is not p["temporal"]:
                added[kind] += 1
                if first is not None and t < first:
                    added["before_first"] += 1
                if target["kind"] == "unmarked":
                    added["unmarked_sequence"] += 1
                history.append(t)
        if history:
            added["views"] += 1
            added["separate_intervals"] += 1 + sum(
                y - x > 120 for x, y in zip(history, history[1:])
            )
        combined[key] = new
    result = metrics.score(combined, labels, "development")
    return dict(
        standalone_first_minute_frames=local,
        additional=added,
        first_minute=result["first_minute"],
        by_date=result["archive_dates"],
        overall=result["by_frame"]["temporal"],
        details=result["details"],
        before=result["before_first_mark"]["temporal"],
        interference=result["controls"]["interference"]["temporal"],
    )


def external(root, rows, predictions):
    """Separate French positive photographs. No full timeline or alert claims."""
    base = root / "追加日期"
    labels = regions.read(base / "labels.json", LABELS)
    source = regions.read(base / "inputs.json", regions.sage.FR50_PIN)
    targets = {}
    for ref, truth in zip(source, labels, strict=True):
        check(ref["digest"] == truth["digest"])
        if ref["target"]:
            check(len(truth["boxes"]) == 1 and metrics.valid(truth["boxes"][0]))
            targets[ref["digest"]] = truth["boxes"]
    check(len(targets) == 50 and {p["key"] for p in rows} == targets.keys())
    result = dict(
        total=len(rows),
        paired=sum(p["response"] is not None for p in rows),
        triggered=sum(bool(p["response"]) for p in rows),
    )
    for mode in MODES[1:]:
        counts = Counter()
        for p in rows:
            box = predict(predictions.get(p["key"]), mode)
            hit = metrics.match(dict(response=bool(box), box=box), targets[p["key"]])
            counts.update(dict(zip(metrics.MEASURES, map(int, hit), strict=True)))
        result[mode] = counts
    return result


def summary(root, earlier, folder):
    packets, main = regions.load_archive(root, earlier)
    photos, fr = regions.france(root)
    index, predictions = outputs(folder, main + fr)
    labels = metrics.history_labels(root)
    results = {mode: paired(packets, labels, predictions, mode) for mode in MODES}
    original = results["baseline"]
    check(
        original["first_minute"]["common"]["units"] == 47
        and original["first_minute"]["common"]["temporal"]["iou50"] == 3
    )
    for arm in results.values():
        detail = arm.pop("details")
        for unit in ("all", "common"):
            arm[unit + "_positions"] = {
                k: x[unit]["temporal"]["iou50"]
                for k, x in detail.items()
                if x[unit]["temporal"]["iou50"] is not None
            }
    base = original["common_positions"]
    for arm in results.values():
        check(
            all(
                k in arm["common_positions"] and arm["common_positions"][k] <= delay
                for k, delay in base.items()
            )
        )
    return dict(
        index=index,
        source=sha256(Path(__file__).read_bytes()).hexdigest(),
        development=results,
        france=external(root, photos, predictions),
        primary="raccoon-near",
        acceptance=False,
        field_evidence=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "earlier", "folder"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    result = summary(**vars(args))
    print(freeze(args.folder / "assessment.json", result))
