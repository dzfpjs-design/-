"""Post-freeze scoring of past-only frames, first-visible times and review workload."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from scripts import fire_auxiliary_inputs as aux, fire_early_gallery as gallery
from scripts import fire_subspace_rank as rank, fire_shift_replay as shift
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import read, require
from scripts.fire_stream_gaps import iou

replay = rank.replay
cite = replay.cite
RUN = "93de65243808db418746162d4f196108666b20f06cb29135dff029288aa9f4c5"


def verified(out):
    index = read(out/"results.json", RUN)
    require(index["code"] == digest(Path(rank.__file__).read_bytes()) and
            index["primary"] == rank.PRIMARY and index["cite"] == rank.CITE, "Different learner")
    calibrated = read(out/"calibration.json",index["calibration"])
    fit = read(out/"model.json",calibrated["model"])
    require(fit["code"] == index["code"] and fit["primary"] == rank.PRIMARY, "Changed fitted rule")
    for method in rank.METHODS:
        scores = [r[method]["score"] for panel in calibrated["rows"].values()
                  for seq in panel.values() for r in seq if r[method]]
        require(calibrated["bounds"][method] == rank.limits(scores), "Unverified threshold")
    panels = {}
    for part, checksum in index["predictions"].items():
        data = read(out/(part+".json"),checksum)
        require(data["calibration"]==index["calibration"] and data["part"]==part, "Wrong panel")
        panels[part] = data["groups"]
    return panels,calibrated["bounds"]


def temporal(row, bounds, tier="strict"):
    return {m:(row[m]["box"] if row[m] and row[m]["score"]>bounds[m][tier] else None)
            for m in rank.METHODS}


def alternatives(vote, weak, row, bounds):
    """Keep every existing response. Supplement only in a previously empty frame."""
    current = vote["temporal"]
    require(bool(current["box"]) == current["response"], "Unlocated response")
    previous = current["box"]
    changes = temporal(row,bounds)
    match = None
    if weak and weak["box"] and weak["score"] >= .2 and any(
            b and iou(weak["box"],b) >= .25 for b in changes.values()):
        match = weak["box"]
    return dict(original=previous, mean=previous or changes["mean"],
                adaptive=previous or changes["adaptive"], supported=previous or match)


def outcome(times, boxes, human, reference):
    """Counting an onset requires the original R frame, its label and no earlier prompt."""
    require(len(times)==len(boxes) and times==sorted(set(times)), "Changed timeline")
    left, right = human["L"],human["R"]
    require(left < right and left in times and right in times, "Missing visibility endpoints")
    i = times.index(right)
    first = next((t for t,b in zip(times,boxes,strict=True) if b is not None),None)
    visible = boxes[i]
    hit = bool(visible and any(iou(visible,b) >= .5 for b in reference))
    return dict(labelled=bool(reference), at_right=bool(visible), located=hit,
                first_located=hit and first==right,
                first_located_within_minute=hit and first==right and right-left<=60,
                prior=first is not None and first<right,
                before_clear=first is not None and first<=left,
                in_gap=first is not None and left<first<right)


def compare_cite(root, groups, bounds):
    tables = cite.opened(replay.citation(root))
    require(groups.keys()==tables.keys(),"Exposure inventory changed")
    refs = cite.annotations(root/"同机位连续观测与火场时延-0213/端点标注",tables)
    folder = root/"固定机位位移与烟雾时序-0207/定位"
    index = cite.verified_json(folder/"boxes-index.json",shift.BOXES)
    positive,controls = {},{}
    coverage = defaultdict(Counter)
    evidence = {}
    for key,(rec,images,votes,original) in tables.items():
        packet = cite.verified_json(folder/(key+".json"),index["views"][key])
        weak = {v["i"]:v for v in shift.packets.verify(packet,index["plan"],key,votes)}
        boxes = defaultdict(list)
        times = []
        for i,(frame,photo,vote,row) in enumerate(zip(rec["frames"],images,votes,groups[key],strict=True)):
            require(row["key"]==photo["sha256"]==vote["sha256"] and row["stamp"]==frame["epoch"],
                    "Mismatched development frame")
            times.append(row["stamp"])
            coverage[rec["role"]][row["state"]] += 1
            for k,b in alternatives(vote,weak.get(i),row,bounds).items():
                boxes[k].append(b)
        if rec["role"] == "no_smoke":
            controls[key] = {m:cite.cite.negative(times,list(map(bool,seq))) for m,seq in boxes.items()}
            require(controls[key]["original"]==original["methods"]["temporal"],"Changed original control")
            controls[key]["motion_only"] = cite.cite.negative(times,[
                None if r["state"]!="available" else bool(temporal(r,bounds)["adaptive"])
                for r in groups[key]])
            continue
        human = rec["human"]
        require(cite.cite.onset(times,list(map(bool,boxes["original"])),human)==original["methods"]["temporal"],
                "Changed original onset")
        right = times.index(human["R"])
        reference = refs[key]["R"]
        positive[key] = {m:outcome(times,b,human,reference) for m,b in boxes.items()}
        evidence[key] = dict(offset=right, image=images[right]["sha256"],
                             reference=reference, regions={m:v[right] for m,v in boxes.items()},
                             state=groups[key][right]["state"])
    require(len(positive)==109 and len(controls)==10, "Missing camera sequences")
    scores = {}
    for method in ("original","mean","adaptive","supported"):
        stats = Counter()
        for entry in positive.values():
            stats.update(entry[method])
            for metric in ("located","first_located","first_located_within_minute"):
                before,after = entry["original"][metric],entry[method][metric]
                stats[metric+"_new"] += int(after and not before)
                stats[metric+"_lost"] += int(before and not after)
        require(stats["labelled"]==102 and not stats["located_lost"],"A previous location disappeared")
        scores[method]=stats
    negatives = {}
    for arm in next(iter(controls.values())):
        data = [row[arm] for row in controls.values()]
        negatives[arm] = {k:sum(len(v[k]) if isinstance(v[k],list) else v[k] for v in data) for k in data[0]}
    return dict(positive=scores,negative=negatives,coverage=coverage,
                at_right=Counter(v["state"] for v in evidence.values())), dict(
                views=positive, controls=controls, evidence=evidence)


def archive(root, old, panels, bounds):
    reference = read(old/"joint.json",gallery.RESULT)
    early = {v["key"]:v for values in reference["groups"].values() for v in values}
    images = read(root/"告警时刻复核/frames.json",aux.TIMELINE)
    rows = {v["key"]:(p,g,v) for p in ("timeline","fresh","extra")
            for g, values in panels[p].items() for v in values}
    require(len(rows)==len(images)==1887 and len(early)==49,"Incomplete historical cohort")
    examples = defaultdict(list)
    status = Counter()
    workload = Counter()
    for exposure in images:
        key = exposure["key"]
        part,group,row = rows.pop(key)
        require((part,group,row["stamp"])==(exposure["part"],exposure["group"],exposure["stamp"]),
                "Different archive exposure")
        if exposure["t"] < 0:
            workload.update(frames=1, available=int(row["state"]=="available"))
            for m,b in temporal(row,bounds).items():
                workload[m] += int(bool(b))
        if key not in early:
            continue
        status[row["state"]] += 1
        require(early[key]["second"]==exposure["t"] and exposure["truth"],"Different early label")
        hits = {"prior":early[key]["hits"]["joint"]}
        for method,box in temporal(row,bounds).items():
            hypotheses = {method:box, method+"_review":temporal(row,bounds,"review")[method],
                          method+"_top":row[method]["box"] if row[method] else None}
            for rule,region in hypotheses.items():
                hits[rule] = bool(region and any(iou(region,b)>=.5 for b in exposure["truth"]))
        examples[group].append(dict(key=key,second=exposure["t"],signals=hits,state=row["state"],
                                    earlier=row["history"],registered=row["registered"]))
    require(not rows and examples.keys()==reference["groups"].keys(),"Unpaired archive group")
    aggregate = defaultdict(Counter)
    for values in examples.values():
        old_hit = any(item["signals"]["prior"] for item in values)
        for rule in values[0]["signals"]:
            hits = [v["second"] for v in values if v["signals"][rule]]
            aggregate[rule].update(frames=len(hits), groups=int(bool(hits)), earlier=int(any(t<60 for t in hits)),
                                   new_groups=int(bool(hits) and not old_hit))
    return dict(results=aggregate,status=status,before=workload),dict(examples)


def day(groups,bounds):
    require(len(groups)==1 and len(next(iter(groups.values())))==1440,"Wrong camera day")
    rows = next(iter(groups.values()))
    result = dict(states=Counter(r["state"] for r in rows))
    for m in rank.METHODS:
        prompts = [r["stamp"] for r in rows if temporal(r,bounds)[m]]
        result[m] = dict(frames=len(prompts),episodes=sum(
            not i or t-prompts[i-1]>300 for i,t in enumerate(prompts)))
    return result


def run(root, old, out):
    panels,bounds = verified(out)
    fi, examples = archive(root,old,panels,bounds)
    ct, frames = compare_cite(root,panels["cite"],bounds)
    detail = seal(out/"detail.json", dict(source=RUN, archive=examples, cite=frames))
    return seal(out/"score.json",dict(detail=detail, code=digest(Path(__file__).read_bytes()),
                archive=fi, cite=ct, days={p:day(panels[p],bounds) for p in ("watch","clear")}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("root","old","out"):
        cli.add_argument(name,type=Path)
    opts = cli.parse_args()
    print(run(opts.root,opts.old,opts.out))
