"""Isolate camera encoding, downsampling, JPEG and registration on the same exposures."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np
import PIL
from PIL import Image
import torch

from generic_agents import instance_live_video_runner as camera
from scripts import fire_plume_faint as fit, fire_plume_original as raw
from scripts.fire_feature_maps import store
from scripts.fire_gateway_keyframes import keyframe, OPTIONS
from scripts.fire_refine_data import checked, checksum, code, read, require, seal

MODEL = "a664c3c53cbaa5e5fc9ba3bd87e15adeed34beb7878d1351a00d020722f189f7"
GROUPS = ("valid", "timeline", "days")
SOURCE = ("watch", "high", "rgb", "native", "source", "plain")
ARMS = (*SOURCE, "independent")
STEP = 96
BATCH = 8
site = raw.site


def protocol():
    return dict(
        models=MODEL, teacher=fit.policy(), versions=[torch.__version__, av.__version__,
            PIL.__version__, cv2.__version__, np.__version__], codec=OPTIONS,
        scripts=code("fire_plume_transmission", "fire_plume_original", "fire_site_data",
                     "fire_gateway_keyframes", "fire_plume_quality", "fire_veil_data"),
        runner=checksum(Path(camera.__file__).read_bytes()), methods=list(ARMS),
        device="mps", step=STEP, batch=BATCH, groups=list(GROUPS),
        field_evidence=False, acceptance=False,
    )


def histories(rows, files):
    """Independent camera clock. Never bridge a size change or an acquisition gap."""
    require(len(rows) == len(files))
    result = {}
    for indices in site.batches(rows):
        recent = deque(maxlen=8)
        for i in indices:
            now = rows[i]["stamp"]
            if recent:
                stamp, j = recent[-1]
                require(stamp < now and i > j)
                if now - stamp > 150 or files[i]["size"] != files[j]["size"]:
                    recent.clear()
            result[i] = [k for _, k in site.history(recent, now)]
            recent.append((now, i))
    return result


def rgb_features(image):
    return raw.resize(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR), 1)


def exposure(payload, file, row, watch, plain):
    require(checksum(payload) == row["digest"] == file["digest"])
    with Image.open(BytesIO(payload)) as source:
        require(list(source.size) == file["size"] and 0 < source.width * source.height <= 16000000)
        rgb = source.convert("RGB")
    frame, packet = keyframe(rgb)
    require(packet == row["packet"])
    uncompressed = frame.to_image()
    require(uncompressed.size == rgb.size)
    retained = []
    jpeg = camera.picture(frame, retain=lambda data, image: retained.append(image))
    require(jpeg == watch and checksum(jpeg) == row["watch"])
    bare = camera.picture(SimpleNamespace(width=rgb.width, height=rgb.height, to_image=rgb.copy))
    require(bare == plain and checksum(bare) == row["plain"])
    preview, = retained
    require(list(preview.size) == row["size"])
    high = camera.picture(frame, quality=90)
    parts = dict(
        watch=raw.resize(raw.decode(watch, row["size"]), 1),
        high=raw.resize(raw.decode(high, row["size"]), 1),
        rgb=rgb_features(preview), native=rgb_features(uncompressed), source=rgb_features(rgb),
        plain=raw.resize(raw.decode(plain, row["size"]), 1),
    )
    return dict(parts=parts, high=checksum(high), sizes=[len(watch), len(high)],
                small={k: cv2.pyrDown(parts[k][0]) for k in ("watch", "source")})


class Inputs:
    def __init__(self, args, name):
        require(name in GROUPS)
        root, _, site_dir, micro, archive, _ = args
        folder, suffix, rows, meta, scores = raw.data.split(*args, name)
        self.folder, self.suffix, self.rows, self.meta = folder, suffix, rows, meta
        self.refs = raw.data.sources(rows, meta, scores)
        self.base, self.files = raw.originals(root, site_dir, name, rows)
        self.independent = histories(rows, self.files)
        pin = raw.data.references(micro, "mps")[2][name]
        self.items = read(archive / "cache" / name, "features", pin)["items"]
        self.identity = [dict(**site.identity(r), digest=r["digest"], source_size=f["size"],
                              packet=r["packet"], plain=r["plain"], previous=self.refs[i],
                              independent=self.independent[i], reason=raw.frozen.reason(meta[i]))
                         for i, (r, f) in enumerate(zip(rows, self.files, strict=True))]

    def load(self, i):
        row, file = self.rows[i], self.files[i]
        data = raw._read(self.base, dict(file=file["file"], sha256=row["digest"]))
        watch = checked(self.folder / (row["digest"] + self.suffix), row["watch"])
        plain = checked(self.folder / (row["digest"] + ".plain.jpg"), row["plain"])
        return exposure(data, file, row, watch, plain)

    def prepare(self, i, cache):
        now = cache[i]
        result = dict.fromkeys(ARMS)
        past = [cache[k] for k in self.refs[i]]
        if past:
            modes, transforms = zip(*(raw.align(now["small"]["watch"], p["small"]["watch"])
                                      for p in past), strict=True)
            require(list(modes) == self.meta[i][1])
            for method in SOURCE:
                prev = [p["parts"][method][0] for p in past]
                result[method] = raw.features(now["parts"][method], prev, transforms, 1)
            require(checksum(result["watch"].tobytes()) == self.items[i]["array"])
        src = self.independent[i]
        if src:
            y, color = now["parts"]["source"]
            refs = [(cache[k]["parts"]["source"][0], cache[k]["small"]["source"]) for k in src]
            result["independent"], _ = site.features((y, now["small"]["source"], color), refs)
        return result

    def batch(self, ids, pool, cache):
        needed = set(ids).union(*(self.refs[i] + self.independent[i] for i in ids))
        for k in list(cache):
            if k not in needed:
                del cache[k]
        missing = sorted(needed - cache.keys())
        cache.update(zip(missing, pool.map(self.load, missing), strict=True))
        return list(pool.map(lambda i: self.prepare(i, cache), ids))


@torch.inference_mode()
def predict(net, batch, arm):
    valid = [row[arm] is not None for row in batch]
    if not any(valid):
        return [None] * len(batch)
    empty = np.zeros(site.SHAPE, np.uint8)
    frames = np.stack([row[arm] if ok else empty for row, ok in zip(batch, valid, strict=True)])
    x = fit.full.networks.encode(torch.from_numpy(frames).to("mps"), torch.tensor(valid, device="mps"))
    return [out if ok else None for out, ok in zip(net(x).cpu().numpy(), valid, strict=True)]


def process(source, net, pool, cache, start, stop):
    rows = []
    for index in range(start, stop, BATCH):
        ids = range(index, min(stop, index + BATCH))
        batch = source.batch(ids, pool, cache)
        choices = [dict(id=i, high=cache[i]["high"], sizes=cache[i]["sizes"], points={}) for i in ids]
        for arm in ARMS:
            for row, frame in zip(choices, predict(net, batch, arm), strict=True):
                point = None if frame is None else fit.full.networks.decode(frame)["quality"][0]
                row["points"][arm] = point
        rows.extend(choices)
    return rows


def validate(block, pin, identities, start):
    require(block["inputs"] == pin and block["start"] == start)
    batch = identities[start:start + STEP]
    for i, (item, identity) in enumerate(zip(block["rows"], batch, strict=True), start):
        require(item["id"] == i and set(item["points"]) == set(ARMS))
        require(len(item["sizes"]) == 2 and all(0 < n <= 1024 * 1024 for n in item["sizes"]))
        for method, point in item["points"].items():
            if method != "independent":
                require(bool(point) == (identity["reason"] == "ok"))
            elif point:
                require(len(identity["independent"]) == 3)
            if point is not None:
                x, y, r, b = point["box"]
                require(0 <= x < r <= 1 and 0 <= y < b <= 1 and 0 <= point["score"] <= 1)
    return block["rows"]


def freeze_group(source, net, output, name, policy, pool):
    path = output / name
    pin = seal(path / "inputs.json", dict(policy=policy, name=name, identities=source.identity))
    parts, cache = [], {}
    for start in range(0, len(source.rows), STEP):
        marker = path / f"{start}.done"
        if marker.exists():
            digest = marker.read_text()
            validate(read(path, str(start), digest), pin, source.identity, start)
        else:
            rows = process(source, net, pool, cache, start, min(start + STEP, len(source.rows)))
            block = dict(inputs=pin, start=start, rows=rows)
            validate(block, pin, source.identity, start)
            digest = seal(path / f"{start}.json", block)
            store(marker, digest.encode())
        parts.append(digest)
        print(name, start, flush=True)
    return seal(path / "index.json", dict(inputs=pin, parts=parts))


def run(args, previous, output):
    model, _ = fit.restore(previous, MODEL, "attenuated")
    model.to("mps")
    policy = seal(output / "protocol.json", protocol())
    with ThreadPoolExecutor(6) as pool:
        groups = {name: freeze_group(Inputs(args, name), model, output, name, policy, pool)
                  for name in GROUPS}
    return seal(output / "index.json", dict(policy=policy, groups=groups))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    raw.data.paths(parser)
    parser.add_argument("destination", type=Path)
    *inputs, previous, destination = vars(parser.parse_args()).values()
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    print("index", run(inputs, previous, destination), flush=True)
