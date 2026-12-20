"""Lock current-image and registered plume predictions before joining any evaluation labels."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import cv2
import torch

from scripts import fire_plume_scale as source
from scripts import fire_plume_quality_fit as train
from scripts.fire_refine_data import checked, code, read, require, seal

data = train.data
detector = train.detector
GROUPS = ("timeline", "days", "additional", *data.COUNTS)
STEP = 96


def policy(pin):
    return dict(
        model=pin,
        config=train.protocol(),
        code=code("fire_plume_scale", "fire_plume_quality_replay"),
        groups=list(GROUPS),
        step=STEP,
    )


def reason(meta):
    clocks, methods, ok = meta
    if ok:
        require(len(clocks) == len(methods) == 3)
        return "ok"
    require(not methods and len(clocks) in (0, 3))
    return "alignment" if clocks else "history"


def validate(entry, rows, meta, start, config, depth):
    watches = [r["watch"] for r in rows[start : start + STEP]]
    require(
        entry["policy"] == config
        and entry["start"] == start
        and entry["watches"] == watches
    )
    require(len(entry["outputs"]) == len(watches))
    for i, item in enumerate(entry["outputs"], start):
        require(
            item["state"] == reason(meta[i])
            and set(item["predictions"]) == set(detector.HEADS)
        )
        for result in item["predictions"].values():
            require(1 <= len(result) <= depth)
            prior = 1.0
            for p in result:
                x, y, r, b = p["box"]
                require(
                    0 <= x < r <= 1 and 0 <= y < b <= 1 and 0 <= p["score"] <= prior
                )
                prior = p["score"]
    return entry["outputs"]


def run_group(args, net, name, policy_pin):
    require(name in GROUPS)
    folder, suffix, rows, meta, old = data.split(*args[:-1], name)
    refs = data.sources(rows, meta, old)
    items = None
    if name in data.DEV:
        key = data.references(args[3], "mps")[2][name]
        items = read(args[4] / "cache" / name, "features", key)["items"]
    output = args[-1] / "replay" / name
    config = seal(
        output / "input.json",
        dict(
            name=name, policy=policy_pin, identity=[data.site.identity(r) for r in rows]
        ),
    )
    depth = 20 if name == "timeline" else 1

    def image(i):
        if refs[i]:
            return source.restore(folder, suffix, rows, refs, meta, items, i)
        row = rows[i]
        return detector.current(
            checked(folder / (row["digest"] + suffix), row["watch"]), row["size"]
        )

    seconds = 0.0
    parts = []
    with ThreadPoolExecutor(6) as workers:
        for start in range(0, len(rows), STEP):
            marker = output / f"{start}.done"
            if marker.exists():
                pin = marker.read_text()
                entry = read(output, str(start), pin)
                validate(entry, rows, meta, start, config, depth)
            else:
                stop = min(len(rows), start + STEP)
                begin = monotonic()
                predictions = []
                for offset in range(start, stop, 24):
                    ix = range(offset, min(stop, offset + 24))
                    frames = list(workers.map(image, ix))
                    modes = [bool(refs[i]) for i in ix]
                    guesses = detector.forecast(net, frames, modes, "mps", depth)
                    for i, result in zip(ix, guesses, strict=True):
                        predictions.append(
                            dict(state=reason(meta[i]), predictions=result)
                        )
                entry = dict(
                    policy=config,
                    start=start,
                    watches=[r["watch"] for r in rows[start:stop]],
                    outputs=predictions,
                )
                validate(entry, rows, meta, start, config, depth)
                seconds += monotonic() - begin
                pin = seal(output / f"{start}.json", entry)
                data.notify(marker, pin)
            parts.append(pin)
            print(name, start, round(seconds, 2), flush=True)
    pin = seal(output / "index.json", dict(identity=config, parts=parts))
    print(name, "ready", pin, flush=True)
    return pin


def predictions(args, name, index):
    require(name in GROUPS)
    _, _, rows, meta, old = data.split(*args[:-1], name)
    data.sources(rows, meta, old)
    folder = args[-1] / "replay" / name
    info = read(folder, "index", index["parts"][name])
    config = info["identity"]
    require(
        read(folder, "input", config)
        == dict(
            name=name,
            policy=index["policy"],
            identity=[data.site.identity(r) for r in rows],
        )
    )
    depth = 20 if name == "timeline" else 1
    for start, key in zip(range(0, len(rows), STEP), info["parts"], strict=True):
        entries = validate(
            read(folder, str(start), key), rows, meta, start, config, depth
        )
        for i, entry in enumerate(entries, start):
            yield rows[i], entry


def run(args, pin):
    net, _ = train.restore(args[-1], pin)
    net.to("mps")
    dest = args[-1] / "replay"
    config = seal(dest / "protocol.json", policy(pin))
    parts = {name: run_group(args, net, name, config) for name in GROUPS}
    print(
        "index", seal(dest / "index.json", dict(policy=config, parts=parts)), flush=True
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    data.paths(parser)
    parser.add_argument("pin")
    options = vars(parser.parse_args())
    digest = options.pop("pin")
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    run(tuple(options.values()), digest)
