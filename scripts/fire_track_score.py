"""Offline multi-plume replay. Ground truth is used after proposal selection only."""
import argparse
from collections import Counter
from pathlib import Path

from generic_agents import smoke_sequence
from scripts import fire_onset_rank, fire_track_detect
from scripts.fire_onset import lock, read, require
from scripts.fire_plume_inputs import file_sha

METHODS = ("top1", "primary", "dual", "tiled")
CUTOFFS = (.5, .2, .1)
MAX_GAP = 240
PINS = {
    "lock.json": "c6e3292b2d251a19debc8a556e934fc47a535fda9787ba3cde3b500e7c893436",
    "多目标/plan.json": "7eb2878cd79efc5b243b37f7bd87ca1d983bc75db2b0355f8760102682877bf2",
    "多目标/predictions.json": "930f283064829f4cfd495657842b0fa34a6c5a00622c2ada7af4429b8777c351",
}


def _valid(box):
    return smoke_sequence._box(box) is not None


def check_pairs(frames, pairs):
    seen = set()
    for pair in pairs:
        a, b = pair["a"], pair["b"]
        require(type(pair["same_plume"]) is bool and pair["same_fire"] is None,
                "Invalid plume relation")
        require(0 < pair["dt"] == b["stamp"] - a["stamp"], "Invalid interval")
        key = (a["digest"], a["index"], b["digest"], b["index"])
        require(key not in seen, "Duplicate transition")
        seen.add(key)
        for endpoint in (a, b):
            frame = frames[endpoint["digest"]]
            i = endpoint["index"]
            require(frame["group"] == pair["group"] and frame["pool"] == pair["pool"]
                    and endpoint["stamp"] == frame["stamp"] and type(i) is int
                    and 0 <= i < len(frame["boxes"]) and endpoint["box"] == frame["boxes"][i],
                    "Annotation endpoint mismatch")
        witness = pair["witness"]
        require(witness not in (a["digest"], b["digest"])
                and frames[witness]["group"] == pair["group"]
                and frames[witness]["pool"] == pair["pool"], "Invalid witness")
        for field in ("site", "size"):
            require(frames[witness][field] == frames[a["digest"]][field]
                    == frames[b["digest"]][field], "Camera or geometry mismatch")


def load(root):
    """Read a sealed corpus, keyed by original JPEG digest. Never use inference caches."""
    root = Path(root).resolve()
    folder = root / "跟踪核验"
    manifest, plan, batch = (read(folder / name, PINS[name]) for name in
                             ("lock.json", "多目标/plan.json", "多目标/predictions.json"))
    digests = manifest["files"]
    require(plan == batch["plan"] and plan["source"] == digests["inputs"]
            and plan["code"] == file_sha(Path(fire_track_detect.__file__)),
            "Prediction plan mismatch")
    inputs, labels, pairs = (read(folder / (k + ".json"), digests[k])
                             for k in ("inputs", "annotations", "pairs"))
    frames, detections = {}, {}
    for image, frame, row in zip(inputs, labels, batch["values"], strict=True):
        digest = image["digest"]
        require(digest not in frames and digest == row["key"]
                and all(frame[k] == v for k, v in image.items()), "Image binding mismatch")
        src = (root / image["file"]).resolve()
        require(src.is_relative_to(root) and file_sha(src) == digest, "Source JPEG changed")
        require(frame["boxes"] and all(map(_valid, frame["boxes"])), "Invalid annotation")
        for head in ("primary", "secondary"):
            for branch in ("full", "zoom"):
                for item in row[head][branch]:
                    require(_valid(item["box"]) and .1 <= item["score"] <= 1, "Invalid proposal")
        frames[digest], detections[digest] = frame, row
    check_pairs(frames, pairs)
    return frames, detections, pairs


def select(row, method, cutoff):
    """Full-frame primary wins exact ties. No pair or label input."""
    require(method in METHODS and .1 <= cutoff <= 1, "Unsupported method or cutoff")
    items = list(row["primary"]["full"])
    if method in ("dual", "tiled"):
        items.extend(row["secondary"]["full"])
    if method == "tiled":
        for head in ("primary", "secondary"):
            items.extend(row[head]["zoom"])
    kept = fire_track_detect.dedup([x for x in items if x["score"] >= cutoff])
    return kept[:1] if method == "top1" else kept


def match(boxes, selected):
    """Maximize matched count, then total IoU, then total score. Frozen small GT sets."""
    require(len(boxes) <= 12 and all(map(_valid, boxes))
            and all(_valid(x["box"]) for x in selected), "Invalid matching input")
    states = {0: (0., 0., ())}
    for j, proposal in enumerate(selected):
        before = tuple(states.items())
        for i, box in enumerate(boxes):
            if not smoke_sequence._aligned(box, proposal["box"], .5):
                continue
            overlap = fire_onset_rank.iou(box, proposal["box"])
            bit = 1 << i
            for mask, (area, score, path) in before:
                if mask & bit:
                    continue
                value = (area + overlap, score + proposal["score"], path + ((i, j),))
                old = states.get(mask | bit)
                if old is None or value[:2] > old[:2]:
                    states[mask | bit] = value
    return dict(max(states.values(), key=lambda v: (len(v[2]), v[0], v[1]))[2])


def link(a_box, b_box, dt):
    return (0 < dt <= MAX_GAP and a_box is not None and b_box is not None
            and smoke_sequence._aligned(a_box, b_box, .5))


def _relation():
    return dict.fromkeys(("total", "outside_window", "eligible", "missing_first_only",
                          "missing_second_only", "missing_both", "both_localized",
                          "linked", "unlinked"), 0)


def transitions(pairs, located):
    out = {"same": _relation(), "different": _relation()}
    for pair in pairs:
        row = out["same" if pair["same_plume"] else "different"]
        row["total"] += 1
        if not 0 < pair["dt"] <= MAX_GAP:
            row["outside_window"] += 1
            continue
        row["eligible"] += 1
        a, b = (located[pt["digest"]].get(pt["index"]) for pt in (pair["a"], pair["b"]))
        if a is None or b is None:
            row["missing_both" if a is None and b is None else
                "missing_first_only" if a is None else "missing_second_only"] += 1
        else:
            row["both_localized"] += 1
            row["linked" if link(a, b, pair["dt"]) else "unlinked"] += 1
    return out


def evaluate(frames, detections, pairs, method, cutoff):
    located = {}
    counter = Counter()
    for digest, frame in frames.items():
        boxes = frame["boxes"]
        proposals = select(detections[digest], method, cutoff)
        hits = match(boxes, proposals)
        located[digest] = {i: proposals[j]["box"] for i, j in hits.items()}
        unmatched = len(proposals) - len(hits)
        counter.update(images=1, response_images=int(bool(proposals)), hit_images=int(bool(hits)),
                       boxes=len(boxes), hits=len(hits), missed=len(boxes)-len(hits),
                       proposals=len(proposals), unmatched=unmatched,
                       unmatched_images=int(unmatched > 0), multi_images=int(len(boxes) >= 2),
                       multi_simultaneous=int(len(hits) >= 2),
                       multi_complete=int(len(hits) == len(boxes) >= 2))
    return dict(counter, **transitions(pairs, located))


def score(root):
    root = Path(root)
    frames, detections, pairs = load(root)
    report = dict(files=PINS, corpus=read(root / "跟踪核验/lock.json", PINS["lock.json"])["files"],
                  code={Path(f).name: file_sha(Path(f)) for f in (
                      __file__, fire_track_detect.__file__, fire_onset_rank.__file__,
                      smoke_sequence.__file__)},
                  protocol=dict(iou=.5, link_iou=.5, nms=.45, cap=32, seconds=MAX_GAP,
                                reference=.5, exploratory=[.2, .1], physical_fire_ids=0),
                  truth={}, methods={})
    for pool in sorted({f["pool"] for f in frames.values()}):
        subset = {k: f for k, f in frames.items() if f["pool"] == pool}
        steps = [p for p in pairs if p["pool"] == pool]
        truth = {k: dict(enumerate(f["boxes"])) for k, f in subset.items()}
        report["truth"][pool] = transitions(steps, truth)
        for method in METHODS:
            for cutoff in CUTOFFS:
                tag = f"{method}@{cutoff}"
                report["methods"].setdefault(tag, {})[pool] = evaluate(
                    subset, detections, steps, method, cutoff)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    base = parser.parse_args().root
    lock(base / "跟踪核验/多目标/scores.json", score(base))
