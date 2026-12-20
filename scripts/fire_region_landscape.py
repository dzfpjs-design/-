"""Compare the frozen square input with one aspect-preserving full-frame pass."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import threading

import cv2
import numpy as np

from scripts import fire_canopy as net, fire_pixel_views as pixel, fire_still_replay as replay
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

EDGE = 1792


def prepare(image):
    """Scale the long edge, keep aspect, and pad right/bottom only to a multiple of 32."""
    height, width = image.shape[:2]
    check(min(width, height) > 0 and width*height <= 48_000_000)
    scale = EDGE / max(width, height)
    w, h = round(width*scale), round(height*scale)
    check(min(w, h) > 0)
    scaled = cv2.resize(image, (w, h), interpolation=cv2.INTER_LINEAR)
    padded = cv2.copyMakeBorder(scaled, 0, -h % 32, 0, -w % 32, cv2.BORDER_CONSTANT,
                               value=(114, 114, 114))
    batch = np.ascontiguousarray(padded[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32)
    batch /= 255
    return batch, (w, h)


def normalize(raw, padded, size):
    """Express all boxes on a common 1024-unit reference for the post-hoc upper bound."""
    # The actual top-eight decision always uses pixel.unproject on the unscaled model output.
    w, h = size
    check(0 <= padded[0]-w < 32 and 0 <= padded[1]-h < 32)
    pixel.unproject(raw, (0, 0, *padded), size)
    result = raw.astype(np.float64)
    result[:, [0, 2]] *= 1024 / w
    result[:, [1, 3]] *= 1024 / h
    return result


def infer(root, previous, target):
    paths = replay.inputs(root, previous)["reset"]
    check(len(paths) == 208)
    output = target / "宽幅检测"
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    names = sorted(net.MODELS)
    binding = freeze(output / "plan.json", dict(
        keys=sorted(paths), edge=EDGE, padding="right-bottom", models=net.MODELS,
        source=[sha256(Path(f).read_bytes()).hexdigest() for f in
                (__file__, pixel.__file__, net.__file__, net.images.runtime.__file__)],
        versions=[cv2.__version__, net.ort.__version__, np.__version__],
        acceptance=False, field_evidence=False))
    workers = threading.local()

    def process(key):
        dest = output / (key + ".bin")
        path = dest.with_suffix(".json")
        if not path.exists():
            if not hasattr(workers, "models"):
                workers.models = {name: net.load(root / net.HOME / "权重", name) for name in names}
            batch, size = prepare(net.images.runtime._decode(read(root / paths[key], key)))
            padded = (batch.shape[3], batch.shape[2])
            rows = {}
            body = []
            for name, engine in workers.models.items():
                raw, = engine.run(None, {"images": batch})
                rows[name] = pixel.unproject(raw, (0, 0, *padded), size)
                body.append(raw.astype("<f4", copy=False).tobytes())
            data = b"".join(body)
            if dest.exists():
                check(not dest.is_symlink() and dest.read_bytes() == data)
            else:
                publish(dest, data)
            freeze(path, dict(plan=binding, key=key, raw=sha256(data).hexdigest(),
                              size=size, padded=padded, outputs=rows))
        check(not path.is_symlink() and not dest.is_symlink())
        record = json.loads(path.read_bytes())
        check(record["key"] == key and record["plan"] == binding)
        table = np.frombuffer(read(dest, record["raw"]), "<f4").reshape(len(names), 1, 5, -1)
        for name, raw in zip(names, table, strict=True):
            check(record["outputs"][name] ==
                  pixel.unproject(raw, (0, 0, *record["padded"]), record["size"]))
        return key, sha256(path.read_bytes()).hexdigest()

    pins = {}
    with ThreadPoolExecutor(3) as pool:
        for key, pin in pool.map(process, sorted(paths)):
            pins[key] = pin
            if len(pins) % 32 == 0:
                print(len(pins), flush=True)
    return freeze(output / "index.json", dict(plan=binding, frames=pins))


if __name__ == "__main__":
    os.umask(0o077)
    print(infer(*map(Path, sys.argv[1:])))
