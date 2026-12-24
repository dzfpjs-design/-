"""Check discrepancies against independently supplied boxes on the exact earlier exposure."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from scripts import fire_location_change_score as score
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import read, require
from scripts.fire_cite_early_alert import localize
from scripts.fire_cite_disputes import adjacent

SCORE = "3f5a8e9dd73e97037b6625cb5633b3640a668c313e8c8fcce616f1cc0859d72c"


def early(root, old, out):
    result = read(out/"score.json", SCORE)
    require(result["source"]==digest(Path(score.__file__).read_bytes()), "Changed comparison")
    frozen = read(out/"decisions.json",result["detail"])
    require(frozen["source"]==score.RUN, "Unverified decision set")
    tables, clips = score.experiment.inventory(root, old)
    predictions = score.restored(out,clips)
    targets, candidates = {}, []
    for key,rows in clips.items():
        rec = tables[key][0]
        if rec["role"]!="onset":
            continue
        verdicts = frozen["clips"][key]
        frame_scores = predictions[key]["scores"]
        first = {}
        for i,row in enumerate(rows):
            if row["stamp"]>=rec["human"]["R"]:
                break
            passed = str(i) in frame_scores and score.experiment.increased(frame_scores[str(i)])
            for arm,box in score.positions(row,passed).items():
                if box and arm not in first:
                    first[arm] = (i,box)
        require(first.keys()=={m for m,x in verdicts.items() if x["prior"]},"Changed first prompt")
        for arm,(i,box) in first.items():
            stamp = rows[i]["stamp"]
            p = Path(rec["frames"][i]["frame"]).with_suffix(".txt")
            require(not p.is_absolute() and ".." not in p.parts and p.parts[0]==rec["split"]
                    and rec["split"] in ("train","val"), "Unopened exposure")
            name = "pyronear2025/data/"+str(p.parent/"labels"/p.name)
            target = dict(key=key,side=str(stamp),image=rows[i]["sha"],at=stamp)
            require(targets.setdefault(name,target)==target,"Duplicate exposure")
            candidates.append(dict(arm=arm,key=key,at=stamp,image=rows[i]["sha"],box=box,
                from_left=stamp-rec["human"]["L"],from_right=stamp-rec["human"]["R"],
                lost=verdicts["original"]["first_located"]))
    return targets,candidates


def acquire(root, old, out):
    from scripts.fire_shift_locations import acquire as fetch
    from scripts.fire_shift_packets import private
    from scripts.fire_feature_maps import store
    targets, _ = early(root,old,out)
    packet = out/"提前标注"
    private(packet)
    folders = [root/"同机位连续观测与火场时延-0213/端点标注",
               *(root/"首烟分歧与原图复核-0214"/d for d in ("相邻标注","区间标注","首报标注"))]
    for name in targets:
        label = digest(name.encode())+".txt"
        for folder in folders:
            path = folder/label
            if path.is_file() and path.resolve()==path.absolute():
                store(packet/label,path.read_bytes())
                break
    # The pinned archive directory and per-entry CRC are checked for local copies too.
    fetch(score.base.replay.citation(root),packet,targets)


LABELS = "3dd2556144286a52012a5e93711806df34e555fd27ef5c6ad633298ed5353a9b"


def audit(root,old,out):
    targets,cases = early(root,old,out)
    labels = adjacent(out/"提前标注",targets,LABELS)
    require(len(labels)==len(targets)==44 and len(cases)==125,"Different exposure cohort")
    counts = defaultdict(Counter)
    for case in cases:
        match = localize(case["box"],labels[case["key"],str(case["at"])])
        case["evidence"] = match
        arm = case["arm"]
        counts[arm][match["status"]] += 1
        if case["lost"]:
            counts[arm+"_lost"][match["status"]] += 1
    return seal(out/"prior.json",dict(score=SCORE,labels=LABELS,clips=cases,summary=counts,
                source=digest(Path(__file__).read_bytes())))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    for key in ("root","old","out"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--labels",action="store_true")
    args=parser.parse_args()
    if args.labels:
        acquire(args.root,args.old,args.out)
    print(audit(args.root,args.old,args.out))
