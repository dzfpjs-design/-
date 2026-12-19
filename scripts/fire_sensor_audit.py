"""Compare fixed frames and groups without treating them as independent incidents."""
import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.fire_early_path import aligned
from scripts.fire_sensor_replay import PHOTOS, SHIFTS, batches
from scripts.fire_sensor_size import inputs, digest, seal, checked, require, PROFILES

SCORES = "25c064f2d37f287ecbcbf90ea43fd90aba8506c85ba615b2681f82fd4d35cc88"


def count(series, mode):
    ids = ("alarm", "cue", "correct", "located", "weak")
    outcomes = [r[mode] for r in series]
    groups = {r["group"] for r in series}
    reference = {r["group"] for r in series if r["normal"]["located"]}
    now = {r["group"] for r in series if r[mode]["located"]}
    totals = {name: [sum(int(item[name]) for item in outcomes),
                     len({r["group"] for r in series if r[mode][name]})] for name in ids}
    return dict(frames=len(series), groups=len(groups), **totals, new_groups=len(now-reference),
                lost_groups=len(reference-now), new_frames=sum(r[mode]["located"] and not r["normal"]["located"]
                for r in series), lost_frames=sum(r["normal"]["located"] and not r[mode]["located"] for r in series),
                new_alarm=sum(r[mode]["alarm"] and not r["normal"]["alarm"] for r in series),
                lost_alarm=sum(not r[mode]["alarm"] and r["normal"]["alarm"] for r in series),
                bytes=sum(item["bytes"] for item in outcomes))


def change(sequence):
    """A shift can both create and erase a hit; report those two effects separately."""
    require(len(sequence) == 1+len(SHIFTS))
    out = {}
    for key in ("alarm", "located", "cue", "correct", "weak"):
        flags = [r[key] for r in sequence]
        out[key] = dict(original=flags[0], any=any(flags), all=all(flags), unstable=any(flags) and not all(flags))
    return out


def report(root, folder):
    _, truth_pin, _, _ = inputs(root)
    labels = json.loads(checked(root/"告警时刻复核/frames.json", truth_pin))
    targets = {r["key"]: r for r in labels}
    directory = folder/"scores"
    frozen = json.loads(checked(directory/"index.json", SCORES))
    policy = json.loads(checked(directory/"method.json", frozen["protocol"]))
    require(policy["photos"] == PHOTOS and policy["shifts"] == list(SHIFTS))
    cases = []
    for (row, photo, base), pin in zip(batches(root, folder), frozen["scores"], strict=True):
        key = row["key"]
        record = json.loads(checked(directory/(key+".json"), pin))
        require(record["key"] == key and record["protocol"] == frozen["protocol"])
        entry = targets.get(key, {})
        truth = entry.get("truth", [])
        marked = row["cohort"] == "marked"
        require(bool(truth) == marked)
        if marked:
            require(row["group"] == entry["group"] and row["t"] == entry["t"])
        early = marked and 0 <= entry["t"] <= 60
        case = dict(key=key, group=row["group"], cohort=row["cohort"], t=row["t"], early=early)

        def flags(result):
            return dict(alarm=result["alarm"], weak=result["weak"], cue=bool(result["cue"]),
                        correct=result["alarm"] and aligned(result["box"], truth),
                        located=aligned(result["cue"], truth))

        for name in PROFILES:
            frame = photo["images"][name]
            checked(base/(name+".jpg"), frame["sha"])
            prediction = record["scores"][name]
            result = dict(**flags(prediction), bytes=frame["length"])
            if early:
                result["phase"] = change([flags(prediction), *map(flags, prediction["phases"])])
            case[name] = result
        cases.append(case)
    subsets = dict(marked=[r for r in cases if r["cohort"] == "marked"],
                   before=[r for r in cases if r["cohort"] == "before"],
                   controls=[r for r in cases if r["cohort"] not in ("marked", "before")],
                   early=[r for r in cases if r["early"] and r["t"] < 60],
                   inclusive=[r for r in cases if r["early"]])
    require([len(subsets[k]) for k in ("marked", "before", "controls", "inclusive")] == [450, 134, 540, 49])
    totals = {key: {name: count(part, name) for name in PROFILES} for key, part in subsets.items()}
    phases = {name: {key: dict(Counter(k for r in subsets["inclusive"]
                                      for k, v in r[name]["phase"][key].items() if v))
                     for key in ("alarm", "cue", "located", "correct", "weak")} for name in PROFILES}
    return seal(folder/"result.json", dict(scores=SCORES, script=digest(Path(__file__).read_bytes()),
                totals=totals, phases=phases, cases=cases))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    print(report(args.root.resolve(), args.folder))
