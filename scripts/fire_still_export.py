"""Export a local, offline-only single-image candidate and compare ORT CPU to the MPS replay."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from time import monotonic

import numpy as np
import torch
from torch import nn

from scripts import fire_still_assess as assess
from scripts import fire_still_replay as replay
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

head = replay.head
features = replay.features


def decode(y, limit):
    """One RGB image per inference, normalized x1, y1, x2, y2. Exactly the training decoder."""
    position = y[:, 0].flatten(1).argmax(1)
    best = y.flatten(2).gather(2, position[:, None, None].expand(1, 5, 1)).squeeze(-1)
    size = head.boxmodel.ANCHOR * torch.exp(best[:, 3:5].clamp(-3, 4))
    grid = torch.stack(
        (position % head.WIDTH, torch.div(position, head.WIDTH, rounding_mode="floor")),
        dim=1,
    )
    center = grid.float() + 0.5 + size * best[:, 1:3]
    scale = torch.tensor([head.WIDTH, head.HEIGHT], dtype=y.dtype, device=y.device)
    box = torch.cat(
        ((center - size * 0.5) / scale, (center + size * 0.5) / scale), 1
    ).clamp(0, 1)
    return best[:, 0], box, best[:, 0] > limit


class Portable(nn.Module):
    def __init__(self, detector):
        super().__init__()
        self.encoder = detector.encoder.cpu()
        self.net = detector.net.cpu()
        self.limit = detector.cut

    def forward(self, rgb):
        image = rgb.float().permute(0, 3, 1, 2) / 127.5 - 1
        a, b = self.encoder(image)
        return decode(self.net(a.half().float(), b.half().float()), self.limit)


def export(root, training, cache, out):
    import onnx

    torch.set_num_threads(3)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    detector = replay.Detector(root, training, cache, "mps")
    sample = torch.zeros((1, features.HEIGHT, features.WIDTH, 3), dtype=torch.uint8)
    payload = BytesIO()
    torch.onnx.export(
        Portable(detector).eval(),
        (sample,),
        payload,
        opset_version=17,
        dynamo=False,
        input_names=["rgb"],
        output_names=["logit", "box", "prompt"],
    )
    raw = payload.getvalue()
    onnx.checker.check_model(raw, full_check=True)
    pin = sha256(raw).hexdigest()
    path = out / "smoke-still.onnx"
    if path.exists():
        read(path, pin)
    else:
        publish(path, raw)
    return freeze(
        out / "manifest.json",
        dict(
            artifact=pin,
            encoder=features.source.PIN,
            selection=replay.SELECTED,
            input="RGB uint8 NHWC 1x1216x1792, OpenCV INTER_LINEAR, ignore EXIF",
            output="logit, normalized xyxy, prompt if logit strictly above threshold",
            threshold=detector.cut,
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            onnx=onnx.__version__,
            field_evidence=False,
            acceptance=False,
            deploy=False,
        ),
    )


def verify(root, previous, folder, out, manifest, report):
    import onnxruntime as ort

    config = json.loads(read(out / "manifest.json", manifest))
    check(
        config["code"] == sha256(Path(__file__).read_bytes()).hexdigest()
        and config["selection"] == replay.SELECTED
    )
    raw = read(out / "smoke-still.onnx", config["artifact"])
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        raw, sess_options=options, providers=["CPUExecutionProvider"]
    )
    paths = replay.inputs(root, previous)
    parts, _ = assess.choices(folder)
    groups = json.loads(read(folder / "单帧比较.json", report))["groups"]
    targets = [
        ("reset", g["rows"][0]["key"]) for g in groups if g["control"] or g["missing"]
    ]
    check(len(targets) == 13)
    for split in ("france", "watch", "clear"):
        targets.extend((split, h) for h in sorted(parts[split])[:5])
    rows = []
    for split, key in targets:
        prior = parts[split][key]
        pixels = features.pixels(root, (key, paths[split][key]))
        start = monotonic()
        logit, box, prompt = session.run(None, {"rgb": pixels[None]})
        elapsed = monotonic() - start
        guess = box[0].tolist()
        check(assess.compare.valid(guess) and np.isfinite(logit).all())
        check(bool(prompt[0]) == (float(logit[0]) > config["threshold"]))
        rows.append(
            dict(
                key=key,
                delta=abs(prior["logit"] - float(logit[0])),
                iou=assess.pair.iou(prior["box"], guess),
                same=bool(prompt[0]) == prior["prompt"],
                positive=bool(prompt[0]),
                ms=elapsed * 1000,
            )
        )
    stats = dict(
        images=len(rows),
        matched=sum(r["same"] for r in rows),
        prompts=sum(r["positive"] for r in rows),
        max_delta=max(r["delta"] for r in rows),
        min_iou=min(r["iou"] for r in rows),
        p95_ms=float(np.quantile([r["ms"] for r in rows], 0.95)),
    )
    print(stats)
    return freeze(
        out / "cpu.json",
        dict(
            summary=stats,
            rows=rows,
            manifest=manifest,
            report=report,
            runtime=ort.__version__,
            field_evidence=False,
            acceptance=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "folder", "cache"):
        cli.add_argument(key, type=Path)
    cli.add_argument("--verify", nargs=3, metavar=("PREVIOUS", "MANIFEST", "REPORT"))
    opt = cli.parse_args()
    output = opt.folder / "离线候选"
    if opt.verify:
        prev, m, r = opt.verify
        print(verify(opt.root, Path(prev), opt.folder, output, m, r))
    else:
        print(export(opt.root, opt.folder / "定位训练", opt.cache, output))
