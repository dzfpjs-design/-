"""Score strict three-way single-image support using only frozen public-development proposals."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts import fire_restart_consensus as pair
from scripts.fire_blind_infer import check, freeze

PINS = {
    "plan": "6db4ba9dec7af75aee74d0481ab8fa42d69979393f48de192c67e99294682f8c",
    "reset": "449d8877374bd0a24e59f2abb5de2b250ada917c0f7002830387b47b381ef427",
    "france": "9df5ce9c9f9adf68eda2f9dfd9574be6597dff2b4aa1e05ce504ea640f2eee3e",
    "watch": "1571454f9f1fdd89c800150be6f15e04bac4ea8e4f1113843c6d8814a7efd24d",
    "clear": "9523e4c964b6abe0d6882ca811a584be89d29272a4212c08e60e16c1157bc227",
}
PAIR = "672ff1efff11e9ad07609323bd64d09bcbe6c102af5634d002c0fc4ff215aff8"
DAYS = "fee6b0df28a876a3d1bc97ed612d389a99bd9c381dcd760f3f74c77dfc714511"
FIRST_RECEIPT = "a5f45fff91d337fb1ba135b56ad79db1d84136b1d30be8f01298ddf115a56bcd"
DAY_RECEIPT = "56232bc2aebc933f5f70c5c51a4cd076eef033b2c11b94705e4e8690ff14617b"
RAW = "c8fa507f0105e42c5ca28a5247b95339eb3a4aee2d08f992ac90134a5c88a21c"
LENGTHS = {"reset": 208, "france": 1230, "watch": 1440, "clear": 1440}


def strict(one, raccoon, quokka):
    """Take the first strongest valid pair, then require the localization head to agree."""
    check(type(one["prompt"]) is bool)
    pair.valid([[1, one["box"]]])
    pair.valid(raccoon)
    pair.valid(quokka)
    if not one["prompt"]:
        return None
    selected = None
    score = 0
    for p, a in raccoon:
        if p < pair.WEAK or pair.area(a) >= pair.AREA:
            continue
        for q, b in quokka:
            if (
                q < pair.WEAK
                or pair.area(b) >= pair.AREA
                or pair.iou(a, b) < pair.OVERLAP
            ):
                continue
            if min(p, q) > score:
                score = min(p, q)
                selected = [
                    (p * x + q * y) / (p + q) for x, y in zip(a, b, strict=True)
                ]
    if selected and pair.iou(selected, one["box"]) >= 0.2:
        return selected
    return None


def single(folder, pins):
    plan = pair.verified(folder / "plan.json", pins["plan"])
    check(not plan["acceptance"] and not plan["field_evidence"] and not plan["history"])
    result = {}
    step = plan["block"]
    for split, n in LENGTHS.items():
        ids = plan["folds"][split]
        check(len(ids) == n and len(set(ids)) == n)
        ledger = pair.verified(folder / (split + ".json"), pins[split])
        check(ledger["plan"] == pins["plan"])
        for start, pin in zip(range(0, n, step), ledger["blocks"], strict=True):
            packet = pair.verified(folder / f"{split}-{start:04}.json", pin)
            check(
                packet["plan"] == pins["plan"]
                and list(packet["rows"]) == ids[start : start + step]
            )
            for key, one in packet["rows"].items():
                check(
                    key not in result
                    and one["prompt"] == (one["logit"] > plan["threshold"])
                )
                result[key] = one
    return result, plan["folds"]


def cache(folder, receipt, pin):
    record = pair.verified(folder / "receipt.json", receipt)
    plan = pair.verified(folder / "plan.json", record["plan"])
    rows = pair.verified(folder / "predictions.json", pin)
    check(record["predictions"] == pin and len(rows) == record["frames"])
    check(not record["acceptance"] and not record["field_evidence"])
    return plan, rows, record["plan"]


def raw(root, folder, folds):
    from scripts import fire_canopy_stills as stills, fire_canopy_policy as policy
    from scripts import fire_crop_localization as loc, fire_restart_watch as watch

    plan, prior, binding = cache(folder / "互证", FIRST_RECEIPT, PAIR)
    france = pair.france(root, stills.records(root))
    check(france.keys() == set(folds["france"]))
    probes = set(plan["probes"])
    samples = {}
    hashes = []
    for i in range(28):
        path = folder / "互证" / f"part-{i:03}.json"
        marker = path.with_suffix(".sha256")
        check(not marker.is_symlink())
        code = json.loads(marker.read_bytes())
        hashes.append(code)
        packet = pair.verified(path, code)
        check(packet["plan"] == binding and not samples.keys() & packet["rows"].keys())
        samples.update(packet["rows"])
    check(sha256("".join(hashes).encode()).hexdigest() == RAW)
    check(samples.keys() == set(folds["reset"]) | probes)
    check(all(france[h] == samples[h] for h in probes))
    opened = france | samples
    days, daily, _ = cache(folder / "连续互证", DAY_RECEIPT, DAYS)
    reference = {}
    for day in ("watch", "clear"):
        frames = loc.read(root, loc.SOURCES[day][1])
        check(set(folds[day]) == {r["digest"] for r in frames})
        batches = {
            model: policy.load(root, model, day, pins[day])
            for model, pins in days["indices"].items()
        }
        watch.join(frames, batches, reference)
    check(not opened.keys() & reference.keys())
    for rows, old in ((opened, prior), (reference, daily)):
        check(rows.keys() == old.keys())
        check(
            all(pair.decide(**row) == old[key] for key, row in rows.items()),
            "Frozen candidates changed",
        )
    return opened | reference


def run(root, folder, predictions=None, output=None, pins=None):
    heads, folds = single(predictions or folder / "单帧预测", pins or PINS)
    proposals = raw(root, folder, folds)
    check(heads.keys() == proposals.keys() and len(heads) == 4318)
    result = {h: strict(heads[h], **r) for h, r in proposals.items()}
    print({s: sum(result[h] is not None for h in folds[s]) for s in LENGTHS})
    return freeze(output or folder / "严格互证.json", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    print(run(args.root.resolve(), args.folder, args.predictions, args.output))
