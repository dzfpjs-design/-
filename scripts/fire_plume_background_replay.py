"""Resume camera trials only when every previous block matches the input clock and model."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

import cv2
import torch

from scripts import fire_plume_background_fit as model
from scripts.fire_refine_data import read, require, seal, code

prior = model.background.prior


def policy(pin):
    return dict(
        model=pin,
        training=model.protocol(),
        groups=list(prior.GROUPS),
        step=prior.STEP,
        code=code("fire_plume_background_replay"),
    )


def check(entry, cam, start, identity, name):
    depth = 20 if name == "timeline" else 1
    outputs = prior.validate(entry, cam.rows, cam.meta, start, identity, depth)
    for i, row in enumerate(outputs, start):
        mode = row["mode"]
        require(row["history"] == cam.long[i])
        if row["state"] == "ok":
            require(mode in (("extended", "unaligned") if cam.long[i] else ("short",)))
        else:
            require(mode == row["state"])
    return outputs


def process(args, net, name, config):
    require(name in prior.GROUPS)
    cam = model.background.Camera(args[:-1], name)
    folder = args[-1] / "replay" / name
    identity = seal(
        folder / "input.json",
        dict(
            name=name,
            policy=config,
            identity=[model.background.site.identity(r) for r in cam.rows],
        ),
    )
    parts = []
    depth = 20 if name == "timeline" else 1
    begin = monotonic()
    with ThreadPoolExecutor(6) as workers:
        for start in range(0, len(cam.rows), prior.STEP):
            stem = str(start)
            marker = folder / (stem + ".done")
            if marker.exists():
                pin = marker.read_text()
                check(read(folder, stem, pin), cam, start, identity, name)
            else:
                outputs = []
                stop = min(start + prior.STEP, len(cam.rows))
                for offset in range(start, stop, 24):
                    ids = range(offset, min(stop, offset + 24))
                    samples = list(workers.map(cam.frame, ids))
                    images = [data[0] for data in samples]
                    modes = [bool(cam.refs[i]) for i in ids]
                    guesses = prior.detector.forecast(net, images, modes, "mps", depth)
                    for i, (_, mode), points in zip(ids, samples, guesses, strict=True):
                        outputs.append(
                            dict(
                                state=prior.reason(cam.meta[i]),
                                mode=mode,
                                history=cam.long[i],
                                predictions=points,
                            )
                        )
                entry = dict(
                    start=start,
                    policy=identity,
                    watches=[r["watch"] for r in cam.rows[start:stop]],
                    outputs=outputs,
                )
                check(entry, cam, start, identity, name)
                pin = seal(folder / (stem + ".json"), entry)
                prior.data.notify(marker, pin)
            parts.append(pin)
            print(name, start, round(monotonic() - begin, 2), flush=True)
    cam.load.cache_clear()
    return seal(folder / "index.json", dict(identity=identity, parts=parts))


def run(args, pin):
    net, _ = model.restore(args[-1], pin)
    net.to("mps")
    folder = args[-1] / "replay"
    policy_pin = seal(folder / "protocol.json", policy(pin))
    parts = {name: process(args, net, name, policy_pin) for name in prior.GROUPS}
    return seal(folder / "index.json", dict(policy=policy_pin, parts=parts))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    prior.data.paths(p)
    p.add_argument("model_pin")
    *args, pin = vars(p.parse_args()).values()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    print("index", run(args, pin))
