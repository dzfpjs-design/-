"""Check already scored development groups only. No media, inference or feedback writes."""

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile

PINS = {
    "camera": "5ad6aa823ad797bcf06396b350e0cd07c6c1520ecbd626b9b3e2a5ef8bd77b5f",
    "双模型": "8d2e562f45327600719343bfceafaf70554beeb8fdfaf8dad9f5df88d7c9560b",
    "采样-camera": "abafa26ff42d57af0230c753f668f2b1cab93419f1db50983ff1d083a49551bc",
    "labels": "33dda0887236138c71bdb94121b7311d34a92db631516159582d871d315760bc",
    "inventory": "2c1690661ded16cbf4dace4d2a8b813f00418fb95abbe277b29f83fa071e6022",
    "score": "9e3e5ac737a656181211b3434ae5d65cf752f5d4e8a2fb4af9d7caa65b8e22e6",
}


def require(test):
    if not test:
        raise ValueError("Changed camera archive, frame order or scoring rule")


def load(path, pin):
    require(path.resolve() == path.absolute() and path.is_file())
    data = path.read_bytes()
    require(sha256(data).hexdigest() == pin)
    return json.loads(data)


def iou(a, b):
    if not a or not b:
        return 0.
    x, y, u, v = a
    left, top, right, bottom = b
    overlap = max(0., min(u, right)-max(x, left))*max(0., min(v, bottom)-max(y, top))
    return overlap / ((u-x)*(v-y)+(right-left)*(bottom-top)-overlap)


def match(box, others):
    return max((iou(box, ref) for ref in others), default=0.)


def diagnose(offset, marks, base, joint, head, dual):
    """Keep spatial error, score rejection and missing same-frame evidence distinct."""
    raw = head["before"] if head else None
    passed = bool(head and head["prompt"])
    components = ((dual["box"], dual["primary"], .20),
                  (dual["secondary_box"], dual["secondary"], .50))
    weak = [b for b, score, floor in components
            if b and score >= floor and (b[2]-b[0])*(b[3]-b[1]) < .15]
    agree = match(raw, weak)
    require(joint == base if base else not joint or (joint == raw and agree >= .5 and passed))
    return dict(t=offset, base=bool(base), shown=bool(joint), hit=match(joint, marks) >= .5,
                component=max(match(b, marks) for b, _, _ in components), candidate=match(raw, marks),
                has_box=bool(raw), passed=passed, aligned=agree >= .5, weak=len(weak),
                second=bool(base and passed and iou(base, raw) < .5))


def cause(marked):
    """Furthest observed step within the entire missed group, without mixing frames."""
    require(marked and not any(r["hit"] for r in marked))
    correct = [r for r in marked if r["candidate"] >= .5]
    if not correct:
        return "location" if any(r["has_box"] for r in marked) else "no_box"
    ready = [r for r in correct if r["passed"]]
    if not ready:
        return "score"
    if all(r["base"] for r in ready):
        return "original_preserved"
    if any(r["aligned"] and not r["base"] for r in ready):
        return "other_gate"
    return "no_alignment" if any(r["weak"] and not r["base"] for r in ready) else "no_weak"


def previous(rows, marks):
    # Earlier images have no reference boxes. Never turn proximity into an earlier hit.
    before = [r for r in rows if r["t"] < 0 and r["shown"]]
    if not before:
        return None
    return dict(added=not any(r["base"] for r in before),
                times=[-r["t"] for r in before], overlaps=[match(r["box"], marks) for r in before])


def group_rows(folder, indices, ref, seen):
    def item(part, key, field="ids"):
        index = indices[part]
        row = load(folder/part/(key+".json"), index[field][key])
        require(row["plan"] == index["plan"])
        return row

    group = item("采样-camera", ref["key"], "groups")
    frames = ref["frames"]
    stamps = [r["stamp"] for r in frames]
    require(group["stamps"] == stamps == sorted(set(stamps)) and group["name"] == ref["key"])
    first = next(r for r in frames if r["boxes"])
    full, = group["series"]["full"]
    require(full["visited"] == list(range(len(frames))) and len(frames) == len(group["order"]))
    rows = []
    for i, frame in enumerate(frames):
        key = frame["sha256"]
        require(key == group["order"][i] and key not in seen)
        seen.add(key)
        raw, dual = (item(part, key) for part in ("camera", "双模型"))
        require(raw["key"] == dual["key"] == key)
        base, _, _, _, joint, _ = full["cues"].get(str(i), [None]*6)
        offset = frame["stamp"]-first["stamp"]
        require(offset < 60 and bool(frame["boxes"]) == (offset >= 0))
        row = diagnose(offset, frame["boxes"], base, joint, raw["outputs"]["contrast"], dual["row"])
        rows.append(dict(row, box=joint))
    return rows, first["boxes"]


def compare(folder, french):
    indices = {name: load(folder/name/"index.json", PINS[name]) for name in ("camera", "双模型", "采样-camera")}
    score = load(folder/"camera-score.json", PINS["score"])
    require(score["source"] == PINS["采样-camera"] and all(
        obj[tag] is False for obj in [score, *indices.values()] for tag in ("field_evidence", "acceptance", "deploy")))
    truth = load(french/"labels.json", PINS["labels"])
    inventory = load(french/"inventory.json", PINS["inventory"])
    days = {v["key"]: v["day"] for v in inventory["groups"] if not v["excluded"]}
    require(len(truth) == len(days) == 92 and days.keys() == indices["采样-camera"]["groups"].keys())
    # Same order as the local view. Keep source identifiers and images out of the report.
    ordered = sorted(truth, key=lambda v: (days[v["key"]], v["frames"][0]["sha256"]))
    seen, early, misses = set(), {}, {}
    second = {"all": Counter(), "aligned": Counter()}
    counts = Counter()
    for number, ref in enumerate(ordered, 1):
        rows, first = group_rows(folder, indices, ref, seen)
        marked = [r for r in rows if r["t"] >= 0]
        hit = any(r["hit"] for r in marked)
        lead = previous(rows, first)
        counts.update(hit=int(hit), clean=int(hit and not lead), alerts=sum(r["shown"] for r in rows),
                      missed=int(not hit), before_mark=int(bool(lead)), images=len(rows))
        if lead:
            early[number] = lead
        if not hit:
            misses[number] = dict(cause=cause(marked), details=marked)
        for label, stats in second.items():
            added = [r for r in rows if r["second"] and (label == "all" or r["aligned"])]
            stats.update(groups=int(bool(added)), frames=len(added), unknown=sum(r["t"] < 0 for r in added),
                         off=sum(r["t"] >= 0 and r["candidate"] < .5 for r in added),
                         new_groups=int(not hit and any(r["candidate"] >= .5 for r in added)))
    require(seen == indices["camera"]["ids"].keys() == indices["双模型"]["ids"].keys())
    totals = score["result"]["all"]["full"]["joint"]["total"]
    require(all(totals[k] == v for k, v in counts.items()))
    stats = {}
    for label in ("all", "added"):
        subset = [r for r in early.values() if label == "all" or r["added"]]
        delays = [r["times"][0] for r in subset]
        stats[label] = dict(groups=len(subset), seconds=[min(delays), median(delays), max(delays)],
                            first=sum(r["overlaps"][0] >= .5 for r in subset),
                            latest=sum(r["overlaps"][-1] >= .5 for r in subset))
    return dict(inputs=PINS, counts=counts, early=early, delays=stats, misses=misses, second=second,
                field_evidence=False, acceptance=False, deploy=False)


def save(path, result):
    require(path.parent.resolve() == path.parent.absolute() and not path.parent.stat().st_mode & 0o077)
    data = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, path)
        except FileExistsError:
            require(not path.is_symlink() and path.is_file() and path.read_bytes() == data)
    return sha256(data).hexdigest()


if __name__ == "__main__":
    study, labels, destination = map(Path, sys.argv[1:])
    print(save(destination, compare(study, labels)))
