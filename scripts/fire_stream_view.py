"""Local evidence page for already opened data. No review writes or external assets."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_stream_demand as demand
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

assess = demand.assess
replay = demand.replay
policy = demand.policy
VIDEO = "1d1e8cd55a8a5ec579e2ed6bafe4807c2908da1eb9e0fc882d210b5f986d6a39"
CASES = {"pos05": "厂房右侧可见烟雾", "pos07": "院内桶上方可见烟雾",
         "neg03": "办公室顶灯", "neg07": "树梢与天空"}


def photo(folder, key, raw):
    check(sha256(raw).hexdigest() == key)
    file = folder/(key+".jpg")
    check(not file.is_symlink())
    if not file.exists():
        publish(file, raw)
    check(sha256(file.read_bytes()).hexdigest() == key)
    return key


def single(t, key, base, add, marks):
    # No flag implies no reference. Never infer "no smoke" from an unannotated frame.
    hit = bool(add and any(policy._aligned(add, ref, .5) for ref in marks))
    return dict(t=t, key=key, base=base, proposed=add if not base else None, marks=marks, hit=hit)


def marked(french, target, folder):
    groups = assess.load(target, "camera", demand.FORECAST)
    cache = french/"法国"
    refs = assess.dates.french.labels(cache)
    inventory = assess.dates.french.read(cache, "inventory", assess.dates.french.INVENTORY)
    days = {row["key"]: row["day"] for row in inventory["groups"] if not row["excluded"]}
    check(days.keys() == groups.keys() == refs.keys())
    cases = []
    joint = policy.ARMS.index("joint")
    for seq in replay.source.opening.french.sequences(cache):
        g = groups[seq.key]
        frames = refs[seq.key]["frames"]
        start = min(t for t, (_, boxes, _) in frames.items() if boxes)
        _, _, cues = assess.unpack(g, g["series"]["full"][0])
        views = []
        for i, (stamp, raw, key) in enumerate(zip(seq.epochs, seq.frames(), seq.hashes, strict=True)):
            _, boxes, h = frames[stamp]
            check(h == key == g["order"][i] and stamp == g["stamps"][i])
            row = cues.get(i, [None]*len(policy.ARMS))
            views.append(single(stamp-start, photo(folder, key, raw), row[0], row[joint], boxes))
        first = next((p for p in views if p["hit"] and p["base"]), None)
        best = next((p for p in views if p["hit"]), None)
        before = next((p for p in views if p["t"] < 0 and (p["base"] or p["proposed"])), None)
        if not best:
            category = "miss"
        elif not first:
            category = "gain"
        elif best["t"] < first["t"]:
            category = "early"
        else:
            category = "same"
        chosen = best or next((p for p in views if p["marks"]), None)
        cases.append(dict(day=days[seq.key], items=views, category=category, start=views.index(chosen),
                          prior=views.index(before) if before else -1,
                          original=first["t"] if first else None, result=best["t"] if best else None))
    return sorted(cases, key=lambda x: (x["day"], x["items"][0]["key"]))


def clips(root, previous, target, folder):
    groups = assess.load(target, "video", VIDEO)
    selected = []
    for name, meta, items in replay.source.clips.source.exposures(root, previous):
        if name not in CASES:
            continue
        group = groups[name]
        _, alarms, cues = assess.unpack(group, group["series"]["full"][0])
        check(not alarms and cues and not any(boxes[0] for boxes in cues.values()))
        requested = {i+j for i in cues for j in (-1, 0, 1)}
        views = []
        for i, (pair, raw) in enumerate(replay.source.clips.source.frames(root, meta, items)):
            if not replay.source.clips.usable(name, pair["frame"]) or i not in requested:
                continue
            key = pair["jpeg"]
            check(group["order"][i] == key and group["stamps"][i] == pair["media"])
            heads = cues.get(i, [None]*len(policy.ARMS))
            views.append(dict(key=photo(folder, key, raw), t=pair["media"], old=heads[1], new=heads[2],
                              extra=heads[3], joint=heads[4], history=heads[5]))
        start = next(i for i, v in enumerate(views) if v["old"] or v["new"])
        selected.append(dict(title=CASES[name], items=views, start=start, category="clip"))
    check(len(selected) == len(CASES))
    return sorted(selected, key=lambda c: list(CASES.values()).index(c["title"]))


def build(root, previous, french, target):
    private_folder(target)
    folder = target/"复核画面"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    cases = marked(french, target, folder)
    clips_data = clips(root, previous, target, folder)
    check(len(cases) == 92)
    payload = json.dumps(cases+clips_data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    check("<" not in payload and ">" not in payload)
    template = Path(__file__).with_suffix(".html").read_text()
    check(template.count("__STUDY__") == 1)
    content = template.replace("__STUDY__", payload).encode()
    path = target/"首烟与干扰核对.html"
    check(not path.is_symlink())
    if not path.exists():
        publish(path, content)
    check(path.read_bytes() == content)
    images = sorted({p["key"] for group in cases+clips_data for p in group["items"]})
    return freeze(target/"画面对照.json", dict(camera=demand.FORECAST, video=VIDEO,
                  images=images, page=sha256(content).hexdigest(), **replay.source.FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(build(*map(Path, sys.argv[1:])))
