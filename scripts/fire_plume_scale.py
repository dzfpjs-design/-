"""Offline multiscale proposals. Reuse only the development detector and its registered inputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import cv2
import numpy as np
import torch

from scripts import fire_micro_peaks as decoder
from scripts import fire_veil_data as data
from scripts import fire_refine_data as frozen
from scripts.fire_site_fit import normalize
from scripts.fire_refine_data import checked, code, read, seal, require

SCALES = (0.5, 2)
BATCH = 4
PART = 96


def signature():
    return dict(
        scripts=code(
            "fire_plume_scale",
            "fire_micro_peaks",
            "fire_site_data",
            "fire_veil_data",
            "fire_site_fit",
            "fire_pair_model",
            "fire_fine_data",
        ),
        inputs=data.signature(),
        model=frozen.BASE,
        scales=list(SCALES),
        per_scale=10,
        batch=BATCH,
        part=PART,
        device="mps",
        torch=str(torch.__version__),
        cv=cv2.__version__,
    )


def restore(folder, suffix, rows, refs, meta, items, i):
    def load(j):
        r = rows[j]
        return data.site.geometry(
            checked(folder / (r["digest"] + suffix), r["watch"]), r["size"]
        )

    current = load(i)
    if not refs[i]:
        return None
    arr, methods = data.site.features(current, [load(j)[:2] for j in refs[i]])
    require(arr is not None and methods == meta[i][1] and arr.shape == data.site.SHAPE)
    if items is not None:
        require(items[i]["array"] == data.site.checksum(arr.tobytes()))
    return arr


@torch.inference_mode()
def infer(net, arrays):
    result = [[] for _ in arrays]
    valid = [i for i, x in enumerate(arrays) if x is not None]
    for start in range(0, len(valid), BATCH):
        indices = valid[start : start + BATCH]
        for scale in SCALES:
            size = (int(data.site.W * scale), int(data.site.H * scale))
            interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
            batch = np.stack(
                [cv2.resize(arrays[i], size, interpolation=interp) for i in indices]
            )
            x = normalize(torch.from_numpy(batch).to("mps"), "history")
            raw = net(x).cpu().numpy()
            require(
                raw.shape
                == (
                    len(indices),
                    5,
                    size[1] // decoder.STRIDE,
                    size[0] // decoder.STRIDE,
                )
                and np.isfinite(raw).all()
            )
            for i, frame in zip(indices, raw, strict=True):
                peaks = decoder._peaks(frame[0])[:10]
                result[i].append([decoder._prediction(frame, k) for k in peaks])
    return result


def validate(parts, rows, refs, start, policy):
    watches = [r["watch"] for r in rows[start : start + PART]]
    require(
        parts["policy"] == policy
        and parts["start"] == start
        and parts["watches"] == watches
    )
    predictions = parts["outputs"]
    require(len(predictions) == len(watches))
    for i, pair in enumerate(predictions, start):
        require(len(pair) == (2 if refs[i] else 0))
        for view in pair:
            require(1 <= len(view) <= 10)
            score = 1.0
            for point in view:
                x, y, r, b = point["box"]
                require(
                    0 <= x < r <= 1 and 0 <= y < b <= 1 and 0 <= point["score"] <= score
                )
                score = point["score"]
    return predictions


def policy_key(name, rows):
    return dict(
        name=name, config=signature(), rows=[data.site.identity(r) for r in rows]
    )


def extract(net, args, name):
    folder, suffix, rows, meta, scores = data.split(*args[:-1], name)
    refs = data.sources(rows, meta, scores)
    items = None
    if name in data.DEV:
        pin = frozen.references(args[3], "mps")[2][name]
        items = read(args[4] / "cache" / name, "features", pin)["items"]
    dest = args[-1] / name
    policy = seal(dest / "policy.json", policy_key(name, rows))

    def one(i):
        return restore(folder, suffix, rows, refs, meta, items, i)

    keys = []
    seconds = 0.0
    with ThreadPoolExecutor(5) as workers:
        for start in range(0, len(rows), PART):
            marker = dest / f"{start}.done"
            if marker.exists():
                pin = marker.read_text()
                part = read(dest, str(start), pin)
            else:
                stop = min(len(rows), start + PART)
                begin = perf_counter()
                result = []
                for offset in range(start, stop, 16):
                    arrays = list(
                        workers.map(one, range(offset, min(stop, offset + 16)))
                    )
                    result.extend(infer(net, arrays))
                seconds += perf_counter() - begin
                part = dict(
                    start=start,
                    policy=policy,
                    watches=[r["watch"] for r in rows[start:stop]],
                    outputs=result,
                )
                validate(part, rows, refs, start, policy)
                pin = seal(dest / f"{start}.json", part)
                data.notify(marker, pin)
            validate(part, rows, refs, start, policy)
            keys.append(pin)
            print(name, start, len(rows), round(seconds, 2), flush=True)
    index = dict(policy=policy, parts=keys)
    print(name, "ready", seal(dest / "index.json", index), flush=True)


def predictions(args, name, pin):
    _, _, rows, meta, scores = data.split(*args[:-1], name)
    refs = data.sources(rows, meta, scores)
    dest = args[-1] / name
    index = read(dest, "index", pin)
    policy = index["policy"]
    require(read(dest, "policy", policy) == policy_key(name, rows))
    for start, key in zip(range(0, len(rows), PART), index["parts"], strict=True):
        outputs = validate(read(dest, str(start), key), rows, refs, start, policy)
        for i, pair in enumerate(outputs, start):
            yield rows[i], scores[i], pair


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    data.paths(parser)
    parser.add_argument("names", nargs="+", choices=(*data.DEV, *data.COUNTS))
    opts = vars(parser.parse_args())
    names = opts.pop("names")
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    net = (
        frozen.candidates(opts["site_dir"] / "training", frozen.BASE, "mps")["history"][
            0
        ]
        .eval()
        .to("mps")
    )
    for name in names:
        extract(net, tuple(opts.values()), name)
