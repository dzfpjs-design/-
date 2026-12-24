"""Reproduce decisions before scoring boxes, early groups, trajectories or interference."""
import argparse
import json
from collections import Counter
from io import BytesIO
from pathlib import Path
from time import perf_counter

import numpy as np
from PIL import Image

from scripts import fire_continuity_model as geometry, fire_extent_model as model
from scripts import fire_extent_replay as fitting, fire_first_frame_score as first
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_onset import require

trial = first.trial
replay = trial.replay
REFERENCE = "b7755306684d78968a1911ddc980168d10d6e40dfb858c9b779fb6694619a4be"


def code():
    return {m.__name__:digest(Path(m.__file__).read_bytes())
            for m in (model, geometry, first, trial, trial.track, first.policy, replay, fitting)}


def load_reference(folder):
    source = first.read(folder/"score.json", REFERENCE)
    return first.read(folder/"review.json", source["review"])["predictions"]


def training(root, out, pin):
    """Use labelled training photographs only. Hold out validation sites and archive days."""
    rows, detections = fitting.load(root, out/"detectors", pin)
    sites = {r["site"] for r in rows["train"]}
    require(sites.isdisjoint(r["site"] for r in rows["valid"]), "Shared validation camera")
    originals = json.loads(checked(root/"跟踪核验/inputs.json", replay.pc.batch.INPUTS))
    buckets = []
    for population in [*rows.values(), originals]:
        days = fitting.dates(population) | {geometry.dates(r)[0] for r in population}
        require(all(days.isdisjoint(seen) for seen in buckets), "Repeated calendar day")
        buckets.append(days)
    records = model.fit(rows["train"], detections)
    checksum = seal(out/"fit.json", dict(code=code(), training=pin, records=records))
    return checksum, model.Estimator(records), sites, rows, detections


def infer(rows, estimator, reference=None):
    decisions = {}
    times = []
    for k, views, size in rows:
        require(k not in decisions, "Duplicate observation")
        primary = (reference[k]["primary"] if reference is not None else
                   trial.baseline([[h["peak"] for h in view] for view in views]))
        start = perf_counter()
        choices = model.decide(primary, views, size, estimator)
        times.append((perf_counter()-start)*1000)
        if reference is not None:
            for name in ("strong", "near"):
                require(json.loads(json.dumps(choices[name])) == reference[k]["peak_"+name],
                        "Changed comparison choices")
        for name in ("strong", "near", "supplement"):
            a, b = choices[name], choices[name+"_size"]
            require(b[:len(primary)] == primary and len(a) == len(b) and all(
                    p["score"] == q["score"] and p.get("witnesses") == q.get("witnesses")
                    for p,q in zip(a,b,strict=True)), "Calibration changed the review queue")
        decisions[k] = choices
    require(decisions and (reference is None or decisions.keys() == reference.keys()), "Missing image")
    return decisions, times


def effects(truth, decisions):
    """Report losses even when another photo in the same group rescues a hit."""
    summary = {}
    for name in ("strong", "near", "supplement"):
        counts = Counter()
        gained, lost = [], []
        for k, frame in truth.items():
            before, after = decisions[k][name], decisions[k][name+"_size"]
            n = sum(a["box"] != b["box"] for a,b in zip(before, after, strict=True))
            a = set(trial.track.match(frame["boxes"], before))
            b = set(trial.track.match(frame["boxes"], after))
            counts.update(changed=n, frames=int(n>0), gain=len(b-a), loss=len(a-b))
            if b-a:
                gained.append(k)
            if a-b:
                lost.append(k)
        summary[name] = dict(counts=counts, gained=gained, lost=lost)
    return summary


def early_detail(events, truth, predictions, joins, outputs):
    result = {}
    for group, history in events.items():
        arms = {}
        for name in predictions[history[0]["key"]]:
            seconds = [row["second"] for row in history if row["hits"][name]]
            arms[name] = min(seconds) if seconds else None
        # Post-hoc geometric ceilings. Unavailable to the model and never counted as hits.
        bounds = Counter()
        for row in history:
            k = row["key"]
            views = outputs[joins[k]]["views"]
            for item in first.policy.proposals(views, top=False):
                for b in truth[k]["boxes"]:
                    resize, move = model.ceiling(item.box,b)
                    bounds.update(resize=int(resize>=.5), move=int(move>=.5))
        result[group] = dict(seconds=arms, resize=bool(bounds["resize"]), move=bool(bounds["move"]),
                             available=any(e["hits"]["available"] for e in history),
                             centered=any(e["centered"] for e in history))
    return result


def exposures(rows, joins, outputs):
    for meta, _, raw in rows:
        key = meta["id"]
        require(joins[key] == digest(raw), "Detached photo")
        with Image.open(BytesIO(raw)) as image:
            yield key, outputs[joins[key]]["views"], image.size


def evaluate(root, previous, baseline, reference, out, pin):
    trained, estimator, sites, rows, detections = training(root, out, pin)
    old = load_reference(reference)
    joins, outputs = replay.read(root, previous, baseline/"predictions", first.MODEL)
    raw = {"archive":trial.pc.ordered(root, "archive", trial.pc.REFERENCE["archive"]),
           "vn":list(trial.pc.ordered(root, "vn", trial.pc.REFERENCE["vn"])),
           "timeline":first.clips.ordered(root, previous/"timeline", first.clips.ORIGINAL)}
    predictions, times = {}, []
    groups = {}
    for part, images in raw.items():
        if part == "timeline":
            images = list(images)
            groups = {m["id"]:dict(group=m["group"]) for m,_,_ in images}
        predictions[part], duration = infer(exposures(images, joins[part], outputs), estimator, old[part])
        times.extend(duration)
    stills, frames, seen = first.springs.load(root, baseline, first.SPRINGS)
    photos = {m["id"]:digest(raw) for m,_,raw in frames}
    predictions["springs"], _ = infer(exposures(frames, photos, seen), estimator, old["springs"])

    def validation():
        for row in rows["valid"]:
            key = row["digest"]
            with Image.open(out/"detectors/views"/key/"0.jpg") as img:
                yield key, detections[key], img.size
    predictions["valid"], _ = infer(validation(), estimator)
    frozen = seal(out/"locations.json", dict(fit=trained, archive=first.MODEL, prior=REFERENCE,
                  springs=first.SPRINGS, code=code(), predictions=predictions))
    # Reread frozen decisions before opening the evaluation labels.
    require(first.read(out/"locations.json", frozen)["code"] == code(), "Changed computation")
    archive, photos, original, relations = trial.area.load(root)
    methods = trial.by_method(predictions["archive"])
    require(original == methods["primary"], "Primary changed")
    by_site = {k:dict(v, pool="shared" if v["site"] in sites else "new") for k,v in archive.items()}
    early, histories = first.first_minute(first.read(root/"告警时刻复核/frames.json", first.TIMELINE),
                           archive, predictions["archive"], outputs, joins["archive"])
    require(early["60"]["strong"]["hit_groups"] == 3 and early["60"]["strong"]["groups"] == 28,
            "First-minute baseline changed")
    detail = early_detail(histories, archive, predictions["archive"], joins["archive"], outputs)
    changes = effects(archive, predictions["archive"])
    notes = seal(out/"detail.json", dict(input=frozen, groups=detail, changes=changes))
    valid = {r["digest"]:dict(pool="positive", boxes=[r["box"]]) for r in rows["valid"] if r["box"]}
    control = {r["digest"]:predictions["valid"][r["digest"]] for r in rows["valid"] if not r["target"]}
    added = {k:dict(v, pool="known" if v["known"] else
                   ("added_multi" if len(v["boxes"])>1 else "added_single"))
             for k,v in stills.items() if v["boxes"]}
    pairs = trial.prior.score_archive(archive, photos, relations, methods)
    timing = out/"timing.json"
    if timing.exists():
        require(json.loads(timing.read_bytes())["locations"] == frozen, "Timing for another run")
    else:
        seal(timing, dict(locations=frozen, calls=len(times),
                          ms=np.round(np.percentile(times,[50,95]),3).tolist()))
    return seal(out/"score.json", dict(locations=frozen, detail=notes, early=early, training=pin,
        procedure=digest(Path(__file__).read_bytes()), archive=trial.localization(by_site,methods),
        pairs={name:v["pairs"] for name,v in pairs.items()},
        springs=trial.localization(added, trial.by_method(predictions["springs"])),
        validation=trial.localization(valid, trial.by_method(predictions["valid"])),
        prior_frames=trial.workload(control), masks=trial.masks(root, raw["vn"], predictions["vn"]),
        timeline=first.controls(predictions["timeline"], groups, set(joins["stress"]), 2)))


def ordinal(root, previous, out, index, pin):
    require(pin and index, "Missing checksums")
    score = first.read(out/"score.json", pin)
    frozen = first.read(out/"locations.json", score["locations"])
    fit = first.read(out/"fit.json", frozen["fit"])
    require(fit["code"] == frozen["code"] == code() and frozen["prior"] == REFERENCE
            and score["procedure"] == digest(Path(__file__).read_bytes()), "Changed scoring")
    estimator = model.Estimator(fit["records"])
    groups = {}

    def samples():
        for meta, heads, raw in first.clips.ordered(root, previous/"ordinal", index, extra=True):
            k = meta["id"]
            require(k not in frozen["predictions"]["timeline"], "Shared control photo")
            groups[k] = dict(group=meta["group"])
            views = [[dict(peak=h, proposals=[]) for h in view] for view in heads]
            with Image.open(BytesIO(raw)) as image:
                yield k, views, image.size
    decisions, _ = infer(samples(), estimator)
    probes = {m["id"] for m,_,_ in trial.pc.ordered(root, "stress", trial.pc.REFERENCE["stress"])}
    stats = first.controls(decisions, groups, probes, 18)
    detail = seal(out/"ordinal-locations.json", dict(source=index, fitted=pin, decisions=decisions))
    return seal(out/"ordinal.json", dict(detail=detail, workload=stats))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("previous", type=Path)
    cli.add_argument("baseline", type=Path)
    cli.add_argument("reference", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("pin")
    cli.add_argument("--ordinal")
    args = cli.parse_args()
    if args.ordinal is None:
        print(evaluate(args.root, args.previous, args.baseline, args.reference, args.out, args.pin))
    else:
        print(ordinal(args.root, args.previous, args.out, args.ordinal, args.pin))
