"""Measure which locked extra cues could survive the actual one-MiB screenshot limit.

Retrospective upper bound only. No camera acquisition, live alert, or threshold tuning.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from time import monotonic

from PIL import Image

from generic_agents import fire_frame_detail as detail
from scripts import fire_plume_transmission_pair as pair
from scripts.fire_refine_data import code, read, seal, checksum, require

study = pair.study
trial = study.trial
AGREEMENT = "d11d1fe2842ffbe03be3c26bf7e520b6df7e80c34ee1554b66e30d045d27a756"


def required(identities, item):
    i = item["id"]
    now = identities[i]
    prev = now["previous"][0]
    then = identities[prev]
    require(then["stamp"] + item["gap"] == now["stamp"] and 48 <= item["gap"] <= 72)
    used = {i, prev}
    for j in (i, prev):
        refs = identities[j]["previous"]
        require(len(set(refs)) == len(refs) == 3)
        for k in refs:
            r = identities[k]
            require(0 <= k < j and r["group"] == now["group"] == then["group"]
                    and r["stamp"] < identities[j]["stamp"])
        used.update(refs)
    return sorted(used)


def measure(source, prediction):
    i = prediction["id"]
    row, file = source.rows[i], source.files[i]
    data = trial.raw._read(source.base, dict(file=file["file"], sha256=row["digest"]))
    require(checksum(data) == row["digest"] == file["digest"])
    with Image.open(BytesIO(data)) as original:
        require(list(original.size) == file["size"] and 0 < original.width * original.height <= 16000000)
        frame, packet = trial.keyframe(original.convert("RGB"))
    require(packet == row["packet"])
    retained = []
    standard = trial.camera.picture(frame, retain=lambda _, image: retained.append(image))
    preview, = retained
    require(checksum(standard) == row["watch"] and list(preview.size) == row["size"])
    key = detail.key(row["stamp"] * 1000000, i + 1, standard)
    start = monotonic()
    cache = detail.Originals(start + detail.AGE)
    cache.put(start, key, preview)
    reply = cache.get(key, lossless=True)
    require(0 < len(reply) <= detail.MAX_BYTES and len(standard) == prediction["sizes"][0])
    png = reply.startswith(detail.PNG)
    if png:
        with Image.open(BytesIO(reply)) as decoded:
            require(decoded.mode == "RGB" and decoded.size == preview.size
                    and decoded.tobytes() == preview.tobytes())
    else:
        require(checksum(reply) == prediction["high"] and len(reply) == prediction["sizes"][1])
    return dict(id=i, png=png, size=len(reply), standard=len(standard), sha=checksum(reply))


def audit(source, predictions, items, pool):
    dependencies = {x["id"]: required(source.identity, x) for x in items if x["arm"] == "rgb"}
    require(len(dependencies) == sum(x["arm"] == "rgb" for x in items))
    indices = sorted(set().union(*dependencies.values()))
    frames = list(pool.map(lambda i: measure(source, predictions[i]), indices))
    require([r["id"] for r in frames] == indices)
    missing = {r["id"] for r in frames if not r["png"]}
    eligible = sorted(i for i, refs in dependencies.items() if not missing.intersection(refs))
    return dict(frames=frames, affected=sorted(set(dependencies) - set(eligible)), eligible=eligible,
                samples=len(indices), fallbacks=len(missing), extras=len(dependencies),
                transmitted=sum(r["size"] for r in frames), standard=sum(r["standard"] for r in frames))


def run(args, early, output):
    agreement = read(output, "agreement", AGREEMENT)
    require(agreement["assessment"] == pair.ASSESSMENT)
    assessment = read(output, "assessment", pair.ASSESSMENT)
    groups = study.bound(args[:-1], output, assessment["index"])
    records, _ = study.prior.old.streams(args, early)
    checks = {}
    with ThreadPoolExecutor(3) as pool:
        for name in ("timeline", "days"):
            source, predictions = groups[name]
            rows = records[name]
            items = pair.attach(rows, source.identity, predictions, assessment["limits"])
            require(items == agreement["extras"][name])
            checks[name] = audit(source, predictions, items, pool)
            for i, row in enumerate(rows):
                row["capped"] = row["rgb"] if i in checks[name]["eligible"] else row["baseline"]
    methods = ["baseline", "rgb", "capped"]
    metrics = pair.evaluate(dict(records, additional=[]), methods)
    del metrics["additional"]
    frames = []
    for i, r in enumerate(records["timeline"]):
        prompts = {m: dict(on=bool(r["alarm"] or r["follow"] or r[m]["total"]), box=r[m]["total"])
                   for m in methods}
        frames.append(dict(id=i, event=r["event"], group=r["group"], boxes=r["boxes"], lag=r["lag"],
                           prompts=prompts))
    events = study.prior.summaries(frames, methods, False)
    for m in methods[:2]:
        require(events[m] == agreement["events"][m])
        for name in checks:
            require(metrics[name]["methods"][m] == agreement["metrics"][name]["methods"][m])
    return seal(output / "capped.json", dict(
        agreement=AGREEMENT, acceptance=False, field_evidence=False, checks=checks,
        code=code("fire_transmission_lossless"), encoder=checksum(Path(detail.__file__).read_bytes()),
        cap=detail.MAX_BYTES, events=events, metrics=metrics,
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    trial.raw.data.paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("output_dir", type=Path)
    *inputs, early, output = vars(parser.parse_args()).values()
    trial.cv2.setNumThreads(1)
    trial.torch.set_num_threads(3)
    print("capped", run(inputs, early, output))
