"""Matched first-minute and independent single-image diagnostics on public development data."""

from collections import defaultdict
import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_blind_compare as compare, fire_blind_infer as infer
from scripts import fire_restart_consensus as pair, fire_still_replay as replay
from scripts import fire_canopy_france as france, fire_canopy_stills as stills
from scripts.fire_blind_time import difference
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_still_features import fit_rows
from scripts.fire_crop_localization import read as opened, SOURCES

PINS = {
    "plan": "6db4ba9dec7af75aee74d0481ab8fa42d69979393f48de192c67e99294682f8c",
    "reset": "449d8877374bd0a24e59f2abb5de2b250ada917c0f7002830387b47b381ef427",
    "france": "9df5ce9c9f9adf68eda2f9dfd9574be6597dff2b4aa1e05ce504ea640f2eee3e",
    "watch": "1571454f9f1fdd89c800150be6f15e04bac4ea8e4f1113843c6d8814a7efd24d",
    "clear": "9523e4c964b6abe0d6882ca811a584be89d29272a4212c08e60e16c1157bc227",
    "context": "e7032e0cd8e3eae73d4a47ef74488804a939444b221c14509adbdf6778c452f0",
}
PAIR = "672ff1efff11e9ad07609323bd64d09bcbe6c102af5634d002c0fc4ff215aff8"
REVIEW = "096b73bfc14ce353ea5b65240bd420aa9a2f5bcb6e2da11b88cb286462f99375"
GEOMETRY = "ae0840b2dc4fb562c3d6aeec3ae5580061df62fb6e0b4d11d860add1df9f9652"
ARMS = ("base81", "agreement", "single", "confirmed", "strict")
STRICT = "c4a4ce3a63baab587d969db3cf11508736c26fef4982557527084d77b6101498"
BASELINE = "c30b034e7f3e9176b5e20f2bd5588769a687dabd46b8a4d90e9ac46c1c390c29"
MEASURES = ("response", "covered", "iou50")


def decide(one, duo, strict):
    """Preserve base81; only add a weak pair if an independently fitted single-image head agrees."""
    check(type(one["prompt"]) is bool and compare.valid(one["box"]))
    high, weak = duo["base81"], duo["agreement"]
    check(not high or high == weak)
    for guess in (high, weak):
        if guess is not None:
            pair.valid([guess])
    single = one["box"] if one["prompt"] else None
    candidate = high[1] if high else None
    matched = weak[1] if weak else None
    if not candidate and single and matched and pair.iou(single, matched) >= 0.20:
        candidate = matched
    if strict is not None:
        check(
            single is not None
            and compare.valid(strict)
            and pair.iou(single, strict) >= 0.20
        )
    return dict(
        strict=strict,
        base81=high[1] if high else None,
        agreement=matched,
        single=single,
        confirmed=candidate,
    )


def choices(folder):
    for name, pin in PINS.items():
        read(folder / "单帧预测" / (name + ".json"), pin)
    parts = replay.load(folder / "单帧预测")
    rows = {**parts["reset"], **parts["france"]}
    duo = json.loads(read(folder / "互证/predictions.json", PAIR))
    check(rows.keys() == duo.keys())
    strict = json.loads(read(folder / "严格互证.json", STRICT))
    check(strict.keys() == rows.keys() | parts["watch"].keys() | parts["clear"].keys())
    return parts, {h: decide(r, duo[h], strict[h]) for h, r in rows.items()}


def matches(box, truth):
    values = compare.match(dict(response=box is not None, box=box), truth)
    return dict(zip(MEASURES, (values[0], values[2], values[3]), strict=True))


def summarize(samples, arms=ARMS):
    """One unit per sequence. Each success requires the prediction and truth on the same exposure."""
    result = {}
    for arm in arms:
        hit = [
            {k: any(r["hits"][arm][k] for r in group) for k in MEASURES}
            for group in samples
        ]
        result[arm] = {k: sum(item[k] for item in hit) for k in MEASURES}
    return dict(units=len(samples), frames=sum(map(len, samples)), arms=result)


def union(hits, methods):
    """Measure any hit per metric without mistaking it for a deployable ranking."""
    return {m: any(hits[k][m] for k in methods) for m in MEASURES}


def windows(root, previous, arms):
    reset = previous / "切换视野"
    report = json.loads(read(reset / "restart.json", REVIEW))
    plan = json.loads(read(reset / "plan.json", replay.features.RESET))
    index = json.loads(read(reset / "index.json", report["index"]))
    check(index["run"] == replay.features.RESET)
    labels = compare.history_labels(root)
    by_key = {s.key: s for s in infer.development(root)}
    extra = {}
    for part in infer.PARTS[:-1]:
        _, source, _, target = SOURCES[part]
        for raw, mark in zip(opened(root, source), opened(root, target), strict=True):
            extra[raw["digest"]] = (raw["site"], mark["event"])
    fitted = fit_rows(root, "train") + fit_rows(root, "valid")
    sites = {r["site"] for r in fitted}
    dates = {r["event"] for r in fitted}
    check(not dates.intersection({d for _, d in extra.values()}))
    groups = []
    for item in plan["inputs"]:
        key = item["id"]
        seq = by_key[key]
        old = json.loads((reset / (key + ".json")).read_bytes())
        check(
            old["run"] == index["run"]
            and old["id"] == key
            and digest(old["rows"]) == index["views"][key]
        )
        check(
            item["sha256"] == [p["sha256"] for p in old["rows"]]
            and item["epochs"] == [p["epoch"] for p in old["rows"]]
        )
        rows = []
        control = labels[key]["kind"] == "interference"
        begin = item["epochs"][0]
        for raw in old["rows"]:
            h = raw["sha256"]
            when = raw["epoch"]
            verdict, boxes, pin = labels[key]["frames"][when]
            check(h == pin and h == seq.hashes[seq.epochs.index(when)])
            if verdict == "unknown":
                continue
            check(verdict == ("interference" if control else "smoke"))
            predictions = dict(arms[h])
            for name in ("temporal", "yolo11n"):
                predictions[name] = raw[name]["box"]
            predictions["smokeynet"] = (raw["smokeynet"] or {}).get("box")
            for name in ARMS:
                predictions["plus_" + name] = (
                    predictions["temporal"] or predictions[name]
                )
            hits = {a: matches(box, boxes) for a, box in predictions.items()}
            hits["any_old"] = union(hits, ("temporal", "yolo11n", "smokeynet"))
            hits["any_with_strict"] = union(hits, ("any_old", "strict"))
            rows.append(
                dict(
                    key=h,
                    elapsed=difference(when, begin),
                    hits=hits,
                    pair=raw["smokeynet"] is not None,
                )
            )
        check(rows and (control or rows[0]["elapsed"] == 0))
        groups.append(
            dict(
                id=key,
                control=control,
                rows=rows,
                missing=not any(r["pair"] for r in rows),
                new_site=not control and extra[rows[0]["key"]][0] not in sites,
            )
        )
    smoke = [v for v in groups if not v["control"]]
    methods = (
        *ARMS,
        "temporal",
        "yolo11n",
        "smokeynet",
        "any_old",
        "any_with_strict",
        *("plus_" + k for k in ARMS),
    )
    summary = {}
    for name, batch in (
        ("all", smoke),
        ("missing", [g for g in smoke if g["missing"]]),
        ("new_site", [g for g in smoke if g["new_site"]]),
        ("interference", [g for g in groups if g["control"]]),
    ):
        summary[name] = summarize([g["rows"] for g in batch], methods)
        summary[name + "_first"] = summarize([g["rows"][:1] for g in batch], methods)
    check(
        len(smoke) == 50
        and summary["missing"]["units"] == 7
        and summary["all"]["frames"] == 94
    )
    check(summary["all"]["arms"]["temporal"] == dict(response=7, covered=5, iou50=3))
    return summary, groups


def external(root, arms, baseline):
    methods = (*ARMS, "current", *("plus_" + m for m in ARMS))
    frame_groups = defaultdict(list)
    by_pair = defaultdict(list)
    same_view = {
        r["sha256"]
        for r in json.loads(
            read(root / "外部干扰/manifest.json", stills.SOURCES["外部干扰/manifest"])
        )
        if r["same_view_as_positive"]
    }
    mapping = {
        r["sha256"]: r
        for r in json.loads(
            read(root / "同源复测/labels.json", stills.TARGETS["同源复测/labels"])
        )
    }
    geometry = json.loads(read(root / "同源复测/geometry.json", GEOMETRY))["groups"]
    unknown = 0
    for key, split, boxes in france.references(root):
        if boxes is None:
            unknown += 1
            continue
        existing = baseline[key]
        added = {"plus_" + m: existing or arms[key][m] for m in ARMS}
        decisions = dict(arms[key], current=existing, **added)
        row = dict(key=key, hits={m: matches(decisions[m], boxes) for m in methods})
        frame_groups["marked" if boxes else "negative"].append([row])
        if key in same_view:
            check(not boxes)
            frame_groups["hard_same_view"].append([row])
        if split in ("matched", "extended"):
            pair_id = mapping[key]["group"]
            check(geometry[pair_id]["split"] == split)
            by_pair[pair_id].append((bool(boxes), row))
    check(
        unknown == 12
        and len(by_pair) == 31
        and len(frame_groups["marked"]) == 506
        and len(frame_groups["negative"]) == 712
        and len(frame_groups["hard_same_view"]) == 536
    )
    rates = {k: summarize(v, methods) for k, v in frame_groups.items()}
    for split in ("matched", "extended", "close"):
        items = []
        for key, rows in by_pair.items():
            check(len(rows) == 2 and sum(v for v, _ in rows) == 1)
            if geometry[key]["status" if split == "close" else "split"] == split:
                items.append(dict(rows))
        rates[split] = dict(
            pairs=len(items),
            arms={
                arm: dict(
                    localized_clear=sum(
                        v[True]["hits"][arm]["iou50"]
                        and not v[False]["hits"][arm]["response"]
                        for v in items
                    ),
                    negative=sum(v[False]["hits"][arm]["response"] for v in items),
                )
                for arm in methods
            },
        )
    rates["unknown"] = unknown
    return rates


def main(root, previous, folder):
    parts, predictions = choices(folder)
    base = json.loads(read(folder / "原模型/baseline.json", BASELINE))
    check(base["rows"].keys() == parts["france"].keys())
    actions = {key: prev for key, prev in predictions.items() if key in parts["reset"]}
    check(len(actions) == 208)
    policy = freeze(
        folder / "对照口径.json",
        dict(
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            predictions=PAIR,
            strict=STRICT,
            baseline=BASELINE,
            features=PINS,
            comparison=REVIEW,
            decisions=actions,
            field_evidence=False,
            acceptance=False,
        ),
    )
    smoke, groups = windows(root, previous, actions)
    abroad = external(root, predictions, base["rows"])
    return freeze(
        folder / "单帧比较.json",
        dict(
            plan=policy,
            smoke=smoke,
            groups=groups,
            external=abroad,
            independent_fires=None,
            field_evidence=False,
            acceptance=False,
        ),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for k in ("root", "previous", "folder"):
        cli.add_argument(k, type=Path)
    print(main(**vars(cli.parse_args())))
