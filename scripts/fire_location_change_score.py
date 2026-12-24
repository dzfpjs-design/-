"""Score only after the candidate ledger is locked. Keep every original prompt."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from scripts import fire_location_change as experiment
from scripts.fire_feature_maps import digest, seal
from scripts.fire_onset import read, require, serialize

RUN = "2998aaa6795a7afbb8419f1690e6ad74af436388e6fc4cbe623e0039dc581fc2"
base = experiment.base


def positions(row, passed):
    old = row["original"]
    require(not old or old==row["supported"],"Changed original prompt")
    return dict(original=old, supported=row["supported"],
                semantic=old or (row["box"] if passed else None),
                combined=old or (row["supported"] if passed else None))


def restored(out, clips, pin=RUN):
    index = read(out/"index.json", pin)
    spec = read(out/"protocol.json",index["spec"])
    require(spec["run"]==base.RUN and spec["inventory"]==digest(serialize(clips)) and
            spec["source"]==digest(Path(experiment.__file__).read_bytes()) and
            spec["baseline"]==digest(Path(base.__file__).read_bytes()) and
            spec["image"]==digest(Path(experiment.__file__).with_name("fire_vision_cache.py").read_bytes())
            and index["files"].keys()==clips.keys(),"Changed experiment")
    results = {}
    for key,rows in clips.items():
        block = digest(serialize([index["spec"],key,rows]))
        receipt = read(out/"clips"/(block+".receipt"))
        require(receipt["pin"]==index["files"][key],"Receipt changed")
        data = read(out/"clips"/(block+".json"),receipt["pin"])
        jobs = experiment.selection(rows)
        require(data["block"]==block and set(data["scores"])==set(map(str,jobs)) and
                data["count"]==len({k for i in jobs for k in range(i-experiment.COUNT,i+1)}),
                "Incomplete camera clip")
        results[key] = data
    return results


def score(root, old, out):
    tables,clips = experiment.inventory(root,old)
    results = restored(out,clips)
    references = base.cite.annotations(root/"同机位连续观测与火场时延-0213/端点标注",tables)
    previous = read(old/"score.json",experiment.VERSION)
    frozen = read(old/"detail.json",previous["detail"])["cite"]
    metrics,negative,coverage = (defaultdict(Counter) for _ in range(3))
    details = {}
    for key,rows in clips.items():
        scores = results[key]["scores"]
        boxes = defaultdict(list)
        times = [r["stamp"] for r in rows]
        record = tables[key][0]
        positive = record["role"]=="onset"
        count = coverage[record["role"]]
        for i,row in enumerate(rows):
            if row["box"]:
                count[row["state"]] += 1
            passed = str(i) in scores and experiment.increased(scores[str(i)])
            for m,box in positions(row,passed).items():
                boxes[m].append(box)
                if box and not row["original"]:
                    count[m] += 1
        if positive:
            view = {m:base.outcome(times,seq,record["human"],references[key]["R"]) for m,seq in boxes.items()}
            for m,item in view.items():
                metrics[m].update(item)
                for field in ("located","first_located","first_located_within_minute"):
                    prior = view["original"][field]
                    metrics[m][field+"_new"] += int(item[field] and not prior)
                    metrics[m][field+"_lost"] += int(prior and not item[field])
                if m=="combined":
                    metrics[m]["preserved_gains"] += int(not view["original"]["first_located"]
                        and view["supported"]["first_located"] and item["first_located"])
        else:
            view = {m:base.cite.cite.negative(times,list(map(bool,seq))) for m,seq in boxes.items()}
            for m,item in view.items():
                negative[m].update({k:len(v) if isinstance(v,list) else v for k,v in item.items()})
        for m in ("original","supported"):
            require(frozen["views" if positive else "controls"][key][m]==view[m], "Changed control")
        details[key] = view
    for m in ("original","supported"):
        require(metrics[m]==previous["cite"]["positive"][m] and negative[m]==previous["cite"]["negative"][m],
                "Unmatched aggregate")
    require(len(tables)==119 and metrics["combined"]["labelled"]==102,"Missing reference")
    detail = seal(out/"decisions.json",dict(source=RUN,clips=details))
    return seal(out/"score.json",dict(detail=detail,source=digest(Path(__file__).read_bytes()),
                positive=metrics,negative=negative,coverage=coverage,
                images=sum(d["count"] for d in results.values()),
                seconds=sum(d["elapsed"] for d in results.values())))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    for key in ("root","old","out"):
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    print(score(args.root,args.old,args.out))
