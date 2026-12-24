"""Offline comparison of cross-scale review with and without a second detector."""
import argparse
from collections import Counter
from pathlib import Path

from generic_agents.smoke_regions import local
from scripts import fire_extent_score as study
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import require

first = study.first
trial = study.trial
policy = first.policy
SCORE = "13a82d41b62468a87b37260a51380f3de4f450efe05c8ff200cff72eb1d306e9"


def corroborate(strong, views):
    """At most one supplementary location. Never claim independence for a repeated crop."""
    if strong:
        return list(strong)
    items = study.model.peaks(views)
    for a,b in policy.candidates(items):
        # Two distinct models, plus an overlapping observation of one model at another scale.
        for c in items:
            if (not local(c.box) or c.model not in (a.model, b.model)
                    or bool(c.tile) == bool(a.tile if c.model == a.model else b.tile)):
                continue
            if min(policy.iou(a.box,c.box), policy.iou(b.box,c.box)) >= .25:
                return [dict(box=a.box, score=a.score,
                             witnesses=[(p.tile,p.model,p.rank) for p in (a,b,c)])]
    return []


def compare(rows, previous):
    predictions = {}
    for key, views in rows:
        require(key not in predictions, "Repeated evaluation frame")
        base = previous[key]
        predictions[key] = {k:base[k] for k in ("primary","strong","near","supplement")}
        predictions[key]["joint"] = corroborate(base["strong"], views)
    require(predictions.keys() == previous.keys(), "Unscored photo")
    return predictions


def paired(frames, predictions):
    """Measure displaced hits explicitly. Equal aggregate counts need not be the same targets."""
    totals = Counter()
    for k, frame in frames.items():
        seen = {name:set(trial.track.match(frame["boxes"], p)) for name,p in predictions[k].items()}
        require(seen["strong"] <= seen["joint"], "Strong location removed")
        for arm in ("near","supplement"):
            totals[arm+"_only"] += len(seen[arm]-seen["joint"])
            totals["joint_over_"+arm] += len(seen["joint"]-seen[arm])
    return totals


def evaluate(root, previous, baseline, out, ordinal=None):
    score = first.read(out/"score.json", SCORE)
    prior = first.read(out/"locations.json", score["locations"])
    require(prior["code"] == study.code() and score["procedure"] == digest(Path(study.__file__).read_bytes()),
            "Changed baseline")
    code = digest(Path(__file__).read_bytes())
    predictions, controls = {}, {}
    if ordinal:
        ordinal, control_digest = ordinal
        require(ordinal and control_digest, "Missing checksums")
        reference = first.read(out/"joint.json", ordinal)
        require(reference["code"] == code and reference["baseline"] == SCORE, "Changed observation rule")
        base = first.read(out/"ordinal.json", control_digest)
        details = first.read(out/"ordinal-locations.json", base["detail"])
        require(details["fitted"] == SCORE, "Different model")
        def ordered():
            for meta, heads, _ in first.clips.ordered(root, previous/"ordinal", details["source"], extra=True):
                k = meta["id"]
                controls[k] = dict(group=meta["group"])
                yield k, [[dict(peak=h, proposals=[]) for h in view] for view in heads]
        decisions = compare(ordered(), details["decisions"])
        probes = {m["id"] for m,_,_ in trial.pc.ordered(root, "stress", trial.pc.REFERENCE["stress"])}
        stats = first.controls(decisions, controls, probes, 18)
        sealed = seal(out/"joint-ordinal-locations.json", dict(reference=ordinal, code=code, decisions=decisions))
        return seal(out/"joint-ordinal.json", dict(detail=sealed, stats=stats))

    joins, outputs = study.replay.read(root, previous, baseline/"predictions", first.MODEL)
    for part in ("archive", "timeline", "vn"):
        rows = ((k,outputs[v]["views"]) for k,v in joins[part].items())
        predictions[part] = compare(rows, prior["predictions"][part])
    for m, _, _ in first.clips.ordered(root, previous/"timeline", first.clips.ORIGINAL):
        controls[m["id"]] = dict(group=m["group"])
    frames, images, more = first.springs.load(root, baseline, first.SPRINGS)
    predictions["springs"] = compare(((m["id"],more[digest(raw)]["views"]) for m,_,raw in images),
                                     prior["predictions"]["springs"])
    sealed = seal(out/"joint-locations.json", dict(source=SCORE, code=code, predictions=predictions))
    archive, photos, _, relations = trial.area.load(root)
    methods = trial.by_method(predictions["archive"])
    early, groups = first.first_minute(first.read(root/"告警时刻复核/frames.json", first.TIMELINE),
                        archive, predictions["archive"], outputs, joins["archive"])
    reported = {k:dict(v, pool="known" if v["known"] else
                    ("added_multi" if len(v["boxes"])>1 else "added_single"))
                for k,v in frames.items() if v["boxes"]}
    masks = trial.pc.ordered(root, "vn", trial.pc.REFERENCE["vn"])
    pairs = trial.prior.score_archive(archive, photos, relations, methods)
    return seal(out/"joint.json", dict(code=code, baseline=SCORE, locations=sealed, early=early,
        groups=groups, archive=trial.localization(archive,methods),
        paired=paired(archive,predictions["archive"]), masks=trial.masks(root,masks,predictions["vn"]),
        pairs={name:v["pairs"] for name,v in pairs.items()},
        springs=trial.localization(reported, trial.by_method(predictions["springs"])),
        timeline=first.controls(predictions["timeline"],controls,set(joins["stress"]),2)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("root", "previous", "baseline", "out"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--ordinal", nargs=2, metavar=("JOINT", "CONTROLS"))
    args = cli.parse_args()
    print(evaluate(args.root, args.previous, args.baseline, args.out, args.ordinal))
