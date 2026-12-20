"""Extract original-image context at every open development proposal, including unpaired ones."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

import cv2
import numpy as np
import torch

from scripts import fire_region_extract as region
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

pair = region.region.pair
SIDE = 128
BLOCK = 32
BATCH = 96


def candidates(outputs):
    """One independent anchor per box. Detector association cannot veto a small plume."""
    check(set(outputs) == {"raccoon", "quokka"})
    result = []
    for tag, other in (("raccoon", "quokka"), ("quokka", "raccoon")):
        pair.valid(outputs[tag])
        for i, (p, box) in enumerate(outputs[tag]):
            if pair.area(box) >= pair.AREA:
                continue
            overlap, q = max(((pair.iou(box, b), v) for v, b in outputs[other]), default=(0., 0.))
            w, h = box[2] - box[0], box[3] - box[1]
            if min(w, h) < .001:
                continue
            aux = [math.log(max(.001, p))/7, math.log(max(.001, q))/7,
                   overlap, i/8, float(tag == "raccoon"), math.log(w)/7, math.log(h)/7]
            result.append(dict(box=box, aux=aux, control=False))
    return result


def add_background(records, training):
    """Copy a training candidate and its scores to a prior negative in its own sequence."""
    negatives = defaultdict(list)
    check(set(records) == {r["digest"] for r in training} and len(records) == len(training))
    for r in training:
        if not r["box"] and not r["supplement"]:
            check(r["t"] <= -300)
            negatives[r["group"]].append(r)
    count = 0
    for r in training:
        matches = negatives.get(r["group"])
        key = r["digest"]
        if not r["box"] or r["supplement"] or not matches or not records[key]:
            continue
        overlaps = [(pair.iou(item["box"], r["box"]), i) for i, item in enumerate(records[key])]
        quality, i = max(overlaps)
        if quality < .2:
            continue
        old = max(matches, key=lambda a: a["stamp"])
        check(old["site"] == r["site"] and old["event"] == r["event"] and old["stamp"]+300 <= r["stamp"])
        records[old["digest"]].append(dict(records[key][i], control=True, source=[key, i]))
        count += 1
    return count


def prepare(root, previous, horizon, older):
    rows, raw, files = region.sources(root, previous, horizon, older)
    records = {s: {k: candidates(v) for k, v in values.items()} for s, values in raw.items()}
    extra = add_background(records["train"], rows["train"])
    check(extra > 0 and all(records[k].keys() == files[k].keys() for k in records))
    return rows, records, files


def crop(image, box):
    """Four anchor widths and heights. Sampling uses the original sensor pixels."""
    h, w = image.shape[:2]
    x, y, right, bottom = box
    check(0 <= x < right <= 1 and 0 <= y < bottom <= 1)
    sx, sy = 4*w*(right-x)/SIDE, 4*h*(bottom-y)/SIDE
    ox = (x+right)*w/2 - .5 - (SIDE-1)*sx/2
    oy = (y+bottom)*h/2 - .5 - (SIDE-1)*sy/2
    affine = np.array([[sx, 0, ox], [0, sy, oy]], dtype=np.float64)
    return cv2.warpAffine(image, affine, (SIDE, SIDE),
                          flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)


def pictures(root, name, key, items):
    path = (root / name).resolve(strict=True)
    check(path.is_relative_to(root.resolve()) and 0 < path.stat().st_size <= 20*1024*1024)
    data = read(path, key)
    if not items:
        return []
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    check(image is not None and 0 < image.size <= 48_000_000)
    return [crop(image, r["box"])[:, :, ::-1] for r in items]


def recipe(parts, records, files):
    return dict(encoder=region.features.source.PIN, device="mps", torch=str(torch.__version__),
                cv2=cv2.__version__, side=SIDE, batch=BATCH, block=BLOCK,
                inputs=digest(files), supervision=digest(parts),
                records={s: digest(v) for s, v in records.items()},
                sources=[sha256(Path(f).read_bytes()).hexdigest() for f in
                         (__file__, region.features.__file__, region.__file__, pair.__file__)],
                acceptance=False, field_evidence=False)


def blocks(items):
    keys = sorted(items)
    for i in range(0, len(keys), BLOCK):
        batch = keys[i:i+BLOCK]
        yield str(i), batch, sum(len(items[k]) for k in batch)


def verify(path, token, plan, keys, count):
    info = json.loads(read(path, token))
    check(info["plan"] == plan and info["keys"] == keys and info["count"] == count)
    data = read(path.with_suffix(".bin"), info["data"])
    check(len(data) == count * (256*8*8 + 512*4*4)*2)
    return data


@torch.inference_mode()
def extract(root, previous, horizon, older, out):
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    torch.set_num_threads(3)
    cv2.setNumThreads(1)
    parts, records, files = prepare(root, previous, horizon, older)
    plan = freeze(out / "plan.json", recipe(parts, records, files))
    encoder = region.features.Backbone(read(root / "SmokeyNet/smokeynet.onnx",
                                           region.features.source.PIN)).eval().to("mps")
    indexes = {}
    with ThreadPoolExecutor(5) as pool:
        for part in ("train", "valid", "replay"):
            dest = out / part
            dest.mkdir(mode=0o700, exist_ok=True)
            private_folder(dest)
            index, count = {}, 0
            items = records[part]
            for block, keys, size in blocks(items):
                path = dest / (block + ".json")
                raw = path.with_suffix(".bin")
                check(not path.is_symlink() and not raw.is_symlink())
                if not path.exists():
                    groups = pool.map(lambda k: pictures(root, files[part][k], k, items[k]), keys)
                    arrays = [im for group in groups for im in group]
                    check(size == len(arrays))
                    buffers = []
                    for i in range(0, size, BATCH):
                        batch = torch.from_numpy(np.stack(arrays[i:i+BATCH])).to("mps", torch.float32)
                        fine, coarse = encoder(batch.permute(0, 3, 1, 2)/127.5 - 1)
                        values = torch.cat((fine.flatten(1), coarse.flatten(1)), dim=1)
                        packed = values.half().cpu().numpy()
                        check(np.isfinite(packed).all())
                        buffers.append(packed.astype("<f2", copy=False).tobytes())
                    body = b"".join(buffers)
                    if raw.exists():
                        check(raw.read_bytes() == body)
                    else:
                        publish(raw, body)
                    freeze(path, dict(plan=plan, keys=keys, count=size, data=sha256(body).hexdigest()))
                index[block] = sha256(path.read_bytes()).hexdigest()
                verify(path, index[block], plan, keys, size)
                count += size
                if len(index) % 12 == 0:
                    print(part, min(len(index)*BLOCK, len(items)), count, flush=True)
            indexes[part] = freeze(dest / "index.json", dict(plan=plan, count=count, blocks=index))
            print(part, len(items), count, indexes[part], flush=True)
    return freeze(out / "index.json", dict(plan=plan, splits=indexes))


if __name__ == "__main__":
    os.umask(0o077)
    print(extract(*map(Path, sys.argv[1:])))
