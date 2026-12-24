"""Score first-minute evidence and interference separately, without touching a live workspace."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from generic_agents.smoke_sequence import _aligned
from scripts import fire_first_frame_review as review, fire_springs_score as springs
from scripts.fire_auxiliary_inputs import TIMELINE
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import read, require

trial = review.trial
policy = review.policy
clips = trial.replay.controls
MODEL = "bce4fd8f4fb21eac74e86453b71b73298cbf1b006c8cb6f6dd3eacbf67d8e4ff"
SPRINGS = "0aaae0cee7f5816fa6cd10705096a17add40e962138a39383864453baa9cf90c"
REFERENCE = "db8af642e8305782de388e3bf36266a4325dc2469a7ea8acb2ef3919a17c0e9d"


def first_minute(timeline, frames, predictions, results, joins):
    """The archive clock is a proxy. Multiple photos or stations never certify an incident."""
    groups = defaultdict(list)
    clocks, seen = {}, set()
    for row in timeline:
        if not row["truth"] or not 0 <= row["t"] <= 60:
            continue
        key, group, stamp = row["key"], row["group"], row["stamp"]
        target = frames[key]
        require(key not in seen and target["group"] == group and target["stamp"] == stamp and
                target["boxes"] == row["truth"] and type(row["t"]) is int and
                clocks.setdefault(group, stamp-row["t"]) == stamp-row["t"], "Detached early label")
        seen.add(key)
        choices = predictions[key]
        views = results[joins[key]]["views"]
        any_box = list(policy.proposals(views, top=False))
        top = list(policy.proposals(views, top=True))
        # Upper bounds inspect labelled locations after selection and are never serving rules.
        def aligned(items):
            return [p for p in items if any(_aligned(b, p.box, .5)
                                            for b in row["truth"])]
        found = aligned(any_box)
        best_overlap = max((policy.iou(b, p.box) for p in any_box for b in row["truth"]), default=0.)
        centered = any(b[0] <= (p.box[0]+p.box[2])/2 <= b[2] and
                       b[1] <= (p.box[1]+p.box[3])/2 <= b[3]
                       for p in any_box for b in row["truth"])
        selected = {name:bool(trial.track.match(row["truth"], v)) for name, v in choices.items()}
        selected.update(available=bool(found), peak_available=bool(aligned(top)),
                        strong_available=any(p.score >= .5 for p in found))
        for model in range(3):
            selected["available_model_"+str(model)] = any(p.model == model for p in found)
        groups[group].append(dict(key=key, second=row["t"], hits=selected,
                                  centered=centered, overlap=best_overlap,
                                  best=max((p.score for p in found), default=None)))
    require(bool(groups), "No early evidence")
    summary = {}
    for cutoff in (59, 60):
        counts = defaultdict(Counter)
        for events in groups.values():
            eligible = [e for e in events if e["second"] <= cutoff]
            if not eligible:
                continue
            for name in eligible[0]["hits"]:
                seconds = [e["second"] for e in eligible if e["hits"][name]]
                counts[name].update(groups=1, frames=len(eligible), hit_groups=int(bool(seconds)),
                                    hit_frames=len(seconds), missed=int(not seconds))
                if seconds:
                    counts[name]["first_"+str(min(seconds))] += 1
        summary[str(cutoff)] = counts
    return summary, groups


def diagnose(groups):
    """Partition each group once. A center inside the label is not a localization hit."""
    reasons = Counter()
    for events in groups.values():
        require(events, "Empty early group")
        if any(e["hits"]["peak_strong"] for e in events):
            reason = "selected"
        elif any(e["hits"]["available"] for e in events):
            reason = "not_selected"
        elif any(e["centered"] for e in events):
            reason = "center_only"
        elif any(e["overlap"] > 0 for e in events):
            reason = "overlap_only"
        else:
            reason = "no_overlap"
        reasons[reason] += 1
    return reasons


def controls(predictions, flags, probes, expected):
    require(predictions.keys() == flags.keys(), "Missing review metadata")
    groups = defaultdict(dict)
    for key, row in flags.items():
        groups[row["group"]][key] = predictions[key]
    require(len(groups) == expected and all(len(g) == 180 and len(g.keys() & probes) == 4
                                              for g in groups.values()), "Incomplete clip")
    return dict(total=trial.workload(predictions),
                per_clip={g:trial.workload(values) for g, values in groups.items()},
                excluding_probes=trial.workload({k:v for k,v in predictions.items() if k not in probes}))


def snapshot():
    return {m.__name__:digest(Path(m.__file__).read_bytes())
            for m in (review, policy, trial, trial.track, trial.pc.rule, trial.runtime, springs, clips)}


def score(root, previous, base, out):
    joins, results = trial.replay.read(root, previous, base/"predictions", MODEL)
    archive, photos, originals, relations = trial.area.load(root)
    predictions, flags = {}, {}
    vn = list(trial.pc.ordered(root, "vn", trial.pc.REFERENCE["vn"]))
    sets = {"archive":trial.pc.ordered(root, "archive", trial.pc.REFERENCE["archive"]),
            "timeline":clips.ordered(root, previous/"timeline", clips.ORIGINAL), "vn":vn}
    for part, rows in sets.items():
        predictions[part], flags[part] = review.compare(
            rows, joins[part], results, originals if part == "archive" else None)
    frames, rows, added = springs.load(root, base, SPRINGS)
    predictions["springs"], flags["springs"] = review.compare(
        rows, {m["id"]:digest(raw) for m,_,raw in rows}, added)
    samples = {k:dict(v, pool="known" if v["known"] else
                      ("added_multi" if len(v["boxes"])>1 else "added_single"))
               for k,v in frames.items() if v["boxes"]}
    require(len(samples) == 35 and len(archive) == 462, "Unexpected labelled sample")
    code = snapshot()
    frozen = seal(out/"review.json", dict(model=MODEL, springs=SPRINGS, code=code,
                  predictions=predictions, flags=flags))
    prior = read(base/"score.json", REFERENCE)
    prior_predictions = read(base/"decisions.json", prior["decisions"])["predictions"]
    for part in sets:
        for key, choices in predictions[part].items():
            for name in ("primary", "peak_strong", "peak_near"):
                require(json.loads(json.dumps(choices[name])) ==
                        prior_predictions[part][key][name], "Unreproduced comparator")
    early, events = first_minute(read(root/"告警时刻复核/frames.json", TIMELINE), archive,
                                 predictions["archive"], results, joins["archive"])
    require((early["60"]["primary"]["groups"], early["60"]["primary"]["frames"]) == (28,49),
            "Changed early evaluation set")
    bounds = seal(out/"early.json", dict(review=frozen, source=TIMELINE, events=events))
    methods = trial.by_method(predictions["archive"])
    pairs = trial.prior.score_archive(archive, photos, relations, methods)
    return seal(out/"score.json", dict(review=frozen, source=REFERENCE, early=bounds, onset=early,
                diagnosis=diagnose(events),
                procedure=digest(Path(__file__).read_bytes()), archive=trial.localization(archive, methods),
                paired={name:v["pairs"] for name,v in pairs.items()},
                springs=trial.localization(samples,trial.by_method(predictions["springs"])),
                masks=trial.masks(root, vn, predictions["vn"]),
                timeline=controls(predictions["timeline"], flags["timeline"], set(joins["stress"]), 2)))


def ordinal(root, previous, out, pin, reference):
    """No clock interpolation. Consume all 18 clips only after their pinned index is complete."""
    require(pin and reference, "Missing index or reference checksum")
    baseline = read(out/"score.json", reference)
    prior = read(out/"review.json", baseline["review"])
    require(prior["code"] == snapshot() and baseline["procedure"] == digest(Path(__file__).read_bytes())
            and prior["model"] == MODEL, "Changed experiment")
    records = clips.ordered(root, previous/"ordinal", pin, extra=True)
    predictions, flags = review.compare(records)
    require(not predictions.keys() & prior["predictions"]["timeline"].keys(), "Repeated camera photos")
    probes = {m["id"] for m,_,_ in trial.pc.ordered(root, "stress", trial.pc.REFERENCE["stress"])}
    scored = controls(predictions, flags, probes, 18)
    frozen = seal(out/"ordinal-review.json", dict(input=pin, reference=reference,
                  predictions=predictions, flags=flags))
    return seal(out/"ordinal.json", dict(review=frozen, workload=scored))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--ordinal", nargs=2, metavar=("INDEX", "SCORE"))
    args = parser.parse_args()
    if args.ordinal:
        print(ordinal(args.root, args.previous, args.out, *args.ordinal))
    else:
        print(score(args.root, args.previous, args.base, args.out))
