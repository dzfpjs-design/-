"""Single-exposure, fully convolutional features from the pinned smoke image encoder.

No fabricated previous frame, labels, temporal network, or PTZ holdout. Private development only.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from time import monotonic

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scripts import fire_sage_onnx as source
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, development, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_fine_data import manifest

WIDTH, HEIGHT = 1792, 1216
RESET = "440ec3b62b372267d7075416e4f2912ddb3209e93f58e6776f8e9f3641774c9f"
BATCH = 4


def parameters(raw):
    check(len(raw) == source.SIZE and sha256(raw).hexdigest() == source.PIN)
    fields = source.fields
    graph = fields(fields(raw)[7][0])

    def text(field):
        return bytes(field).decode("ascii")

    weights = {}
    for part in map(fields, graph[5]):
        name = text(part[8][0])
        if name.isdigit() and 1391 <= int(name) <= 1497:
            check(
                part[2] == [1] and len(part[9]) == 1 and not part[13] and not part[14]
            )
            weights[name] = torch.from_numpy(
                np.frombuffer(part[9][0], dtype="<f4").reshape(part[1]).copy()
            )
    layers = []
    for node in map(fields, graph[1][27:113]):
        op = text(node[4][0])
        args = list(map(text, node[1]))
        dest = text(node[2][0])
        check(op in ("Conv", "MaxPool", "Relu", "Add"))
        attr = {text(a[1][0]): a[8] or a[3] for a in map(fields, node[5])}
        layers.append((op, args, dest, attr))
    check(
        len(weights) == 72
        and len(layers) == 86
        and layers[-1][2] == "499"
        and layers[69][2] == "476"
    )
    return weights, layers


class Backbone(nn.Module):
    def __init__(self, raw):
        super().__init__()
        weights, self.layers = parameters(raw)
        self.reads = Counter()
        for op, args, _, _ in self.layers:
            self.reads.update(args[:2] if op == "Add" else args[:1])
        for name, w in weights.items():
            self.register_buffer(name, w)

    def forward(self, x):
        reads = self.reads.copy()
        env = {"377": x}
        for op, args, dest, a in self.layers:
            image = env[args[0]]
            if op == "Conv":
                value = F.conv2d(
                    image,
                    self.get_buffer(args[1]),
                    self.get_buffer(args[2]),
                    tuple(a["strides"]),
                    tuple(a["pads"][:2]),
                    tuple(a["dilations"]),
                    a["group"][0],
                )
            elif op == "Relu":
                value = F.relu(image)
            elif op == "Add":
                value = image + env[args[1]]
            else:
                value = F.max_pool2d(
                    image,
                    tuple(a["kernel_shape"]),
                    tuple(a["strides"]),
                    tuple(a["pads"][:2]),
                    ceil_mode=bool(a["ceil_mode"][0]),
                )
            env[dest] = value
            for key in args[:2] if op == "Add" else args[:1]:
                reads[key] -= 1
                if not reads[key] and key != "476":
                    del env[key]
        return env["476"], env["499"]


def fit_rows(root, split):
    """Use every boxed frame and at most six earlier controls per training view."""
    check(split in ("train", "valid"))
    rows = manifest(root / "烟羽专用训练/history", split)
    pos = [r for r in rows if r["box"] is not None]
    check(all(r["t"] >= 0 and r["target"] for r in pos))
    controls = []
    for group in sorted({r["group"] for r in rows}):
        options = [
            r
            for r in rows
            if r["group"] == group and not r["target"] and r["t"] <= -300
        ]
        ordered = sorted(options, key=lambda r: r["stamp"])
        n = min(6, len(ordered)) if split == "train" else len(ordered)
        controls.extend(
            ordered[i] for i in np.linspace(0, len(ordered) - 1, n, dtype=int)
        )
    return pos + controls


def sources(root, previous):
    from scripts.fire_canopy_stills import records

    data = {}
    for split in ("train", "valid"):
        data[split] = {
            r["digest"]: str(Path("样本库") / r["file"]) for r in fit_rows(root, split)
        }
    cold = json.loads(read(previous / "切换视野/plan.json", RESET))
    eligible = {h for item in cold["inputs"] for h in item["sha256"]}
    check(
        len(eligible) == 208 and not cold["acceptance"] and not cold["field_evidence"]
    )
    data["reset"] = {
        h: str((s.folder / name).relative_to(root))
        for s in development(root)
        for h, name in zip(s.hashes, s.files, strict=True)
        if h in eligible
    }
    check(set(data["reset"]) == eligible)
    data["france"] = {r["key"]: r["file"] for r in records(root)}
    counts = Counter(h for batch in data.values() for h in batch)
    check(max(counts.values()) == 1, "Repeated inputs across splits")
    return data


def pixels(root, item):
    key, name = item
    path = (root / name).resolve()
    check(
        path.is_relative_to(root)
        and path.is_file()
        and 0 < path.stat().st_size < 20 * 1024**2
    )
    raw = read(path, key)
    image = cv2.imdecode(
        np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION
    )
    check(image is not None and 0 < image.size <= 48_000_000)
    return cv2.cvtColor(
        cv2.resize(image, (WIDTH, HEIGHT), interpolation=cv2.INTER_LINEAR),
        cv2.COLOR_BGR2RGB,
    )


def cache_read(path, pin, count):
    with np.load(BytesIO(read(path, pin)), allow_pickle=False) as body:
        x, y = body["fine"], body["deep"]
    check(
        x.shape == (count, 256, HEIGHT // 16, WIDTH // 16)
        and y.shape == (count, 512, HEIGHT // 32, WIDTH // 32)
    )
    check(x.dtype == y.dtype == np.float16)
    return x, y


def recipe(data, device):
    return dict(
        version=1,
        encoder=source.PIN,
        width=WIDTH,
        height=HEIGHT,
        batch=BATCH,
        torch=torch.__version__,
        cv=cv2.__version__,
        numpy=np.__version__,
        device=device,
        code=sha256(Path(__file__).read_bytes()).hexdigest(),
        parts={k: sorted(v) for k, v in data.items()},
        acceptance=False,
        field_evidence=False,
    )


@torch.inference_mode()
def run(root, previous, out, device):
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    data = sources(root, previous)
    plan = freeze(out / "plan.json", recipe(data, device))
    model = (
        Backbone(read(root / "SmokeyNet/smokeynet.onnx", source.PIN)).eval().to(device)
    )
    with ThreadPoolExecutor(4) as pool:
        for split, items in data.items():
            folder = out / split
            folder.mkdir(mode=0o700, exist_ok=True)
            private_folder(folder)
            keys = sorted(items)
            receipts = []
            begin = monotonic()
            for i in range(0, len(keys), BATCH):
                chunk = keys[i : i + BATCH]
                path = folder / f"{i:05d}.npz"
                record = path.with_suffix(".json")
                if record.exists():
                    saved = json.loads(record.read_bytes())
                    check(saved["inputs"] == chunk and saved["plan"] == plan)
                    for k in chunk:
                        image = (root / items[k]).resolve()
                        check(image.is_relative_to(root))
                        read(image, k)
                    cache_read(path, saved["digest"], len(chunk))
                else:
                    images = np.stack(
                        list(pool.map(lambda k: pixels(root, (k, items[k])), chunk))
                    )
                    image = (
                        torch.from_numpy(images)
                        .to(device, torch.float32)
                        .permute(0, 3, 1, 2)
                        / 127.5
                        - 1
                    )
                    fine, deep = model(image)
                    a, b = [v.to(torch.float16).cpu().numpy() for v in (fine, deep)]
                    check(np.isfinite(a).all() and np.isfinite(b).all())
                    buf = BytesIO()
                    np.savez(buf, fine=a, deep=b)
                    payload = buf.getvalue()
                    pin = sha256(payload).hexdigest()
                    if path.exists():
                        check(not path.is_symlink() and read(path, pin) == payload)
                    else:
                        publish(path, payload)
                    saved = dict(inputs=chunk, plan=plan, digest=pin)
                    freeze(record, saved)
                receipts.append(saved)
                if i % 100 == 0:
                    print(
                        split,
                        i + len(chunk),
                        len(keys),
                        round(monotonic() - begin, 2),
                        flush=True,
                    )
            freeze(
                folder / "index.json",
                dict(plan=plan, files=receipts, id=digest(receipts)),
            )
            print(
                split, "finished", len(keys), round(monotonic() - begin, 2), flush=True
            )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "previous", "out"):
        cli.add_argument(name, type=Path)
    cli.add_argument("--device", choices=("cpu", "mps"), default="mps")
    run(**vars(cli.parse_args()))
