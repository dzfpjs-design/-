"""Sealed FESB archive replay. Only original frames enter the two existing detectors."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import tempfile
import zipfile

SOURCE = "http://wildfire.fesb.hr/index.php?option=com_content&view=article&id=50&Itemid=55"
DOWNLOADS = SOURCE.replace("id=50", "id=59")
# Start index, count, pinned official archive digest and Google Drive object id.
ARCHIVES = {
    "Smoke3": (0, 85, "b9372d59734fd71968164cbb65306c52578e08f000a2fb0514e08a163f48d2c2",
               "1C7bqZyfyEu3pYQg1IChsyrMaXt9lIIlf"),
    "Smoke4": (0, 51, "1407764cfedf384c0a079324ef96eca7dd5ca257be11407e53e5a2cd325d113b",
               "1yHUEkIqQhBWHctGVbBEtnitKUX7Oc2x-"),
    "Smoke5": (0, 28, "a80ef7d1b387d3de58a0ba8c6a9c29cea99a464a0b20c085809665b330f7ea97",
               "1g0_zdG6dKnirSFANfIMrjsi0PEkVW2RC"),
    "NoSmoke1": (6, 50, "2c592a39ed6805208be0277df9097576125d3c6b24c6a1b82144951af2168ffb",
                 "1HRo01a-rHkiCs2AEIX3eU0kljMYgJrs0"),
}
MODELS = ("primary", "secondary")
THRESHOLD = 0.50
SHAPE = (576, 720)


def digest(raw):
    return sha256(raw).hexdigest()


def seal(path, value):
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    if path.read_bytes() != raw:
        raise ValueError(f"封存结果不一致，请核对 {path.name}")
    return digest(raw)


def archive(root, name):
    start, count, expected, _ = ARCHIVES[name]
    raw = (root / (name + ".zip")).read_bytes()
    if digest(raw) != expected:
        raise ValueError(f"原始压缩包校验失败 {name}")
    pairs = {
        n: (f"{name}/Dim{n:04d}.jpeg", f"{name}/Segmentation/Dim{n:04d}.bmp")
        for n in range(start, start + count)
    }
    with zipfile.ZipFile(BytesIO(raw)) as z:
        if sorted(i.filename for i in z.infolist() if not i.is_dir()) != sorted(
            f for pair in pairs.values() for f in pair
        ):
            raise ValueError("分割文件与原片不符")
        for n, (photo, mask) in pairs.items():
            yield n, z.read(photo), z.read(mask)


def truth(raw):
    import cv2
    import numpy as np

    if not raw.startswith(b"BM"):
        raise ValueError("缺少 BMP 分割")
    gray = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.shape != SHAPE:
        raise ValueError("分割尺寸不符")
    return gray == 0


def locate(mask, score, box):
    """The top box uses original-image xyxy. Intersected pixels use half-open slices."""
    if not math.isfinite(score) or not 0 <= score <= 1:
        raise ValueError("模型分数无效")
    result = dict(response=score >= THRESHOLD, center=False, overlap=0, area=0)
    if box is None:
        return result
    x1, y1, x2, y2 = box
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        raise ValueError("模型框无效")
    h, w = mask.shape
    x, y = int((x1 + x2) * w / 2), int((y1 + y2) * h / 2)
    crop = mask[int(y1*h):math.ceil(y2*h), int(x1*w):math.ceil(x2*w)]
    result.update(center=bool(mask[y, x]), overlap=int(crop.sum()), area=int(crop.size))
    return result


def summarize(rows, model):
    smoke = [r for r in rows if r["pixels"]]
    positive = [r for r in smoke if r[model]["response"]]
    center = [r for r in positive if r[model]["center"]]
    return {
        "marked_responses": len(positive),
        "first_marked_response": positive[0]["frame"] if positive else None,
        "first_marked_frame_hit": bool(positive and positive[0] == smoke[0]) if smoke else None,
        "unmarked_responses": sum(r[model]["response"] for r in rows if not r["pixels"]),
        "marked_overlap": sum(r[model]["overlap"] > 0 for r in positive),
        "marked_center": len(center),
        "first_marked_center": center[0]["frame"] if center else None,
        "responses_without_box": sum(r[model]["response"] and not r[model]["area"] for r in rows),
    }


def infer(pair, root, name, seen):
    from generic_agents.smoke_detector import _decode

    rows = []
    for n, raw, bmp in archive(root, name):
        img = _decode(raw)
        if img.shape[:2] != SHAPE:
            raise ValueError("原片尺寸不符")
        pixels = digest(img.tobytes())
        if pixels in seen:
            raise ValueError("发现相同画面")
        seen.add(pixels)
        raw_output = {key: getattr(pair, key)(img) for key in MODELS}
        rows.append(dict(frame=n, jpeg=digest(raw), raw_pixels=pixels, bmp=digest(bmp), **raw_output))
    return rows


def score(root, name, output):
    rows = []
    for (n, raw, bmp), pred in zip(archive(root, name), output, strict=True):
        if (n, digest(raw), digest(bmp)) != (pred["frame"], pred["jpeg"], pred["bmp"]):
            raise ValueError("检测与标注错位")
        mask = truth(bmp)
        rows.append(dict(frame=n, pixels=int(mask.sum()),
                         **{k: locate(mask, *pred[k]) for k in MODELS}))
    marked = [r["frame"] for r in rows if r["pixels"]]
    return dict(frames=len(rows), marked=len(marked), unmarked=len(rows)-len(marked),
                first_marked=marked[0] if marked else None,
                starts_marked=bool(rows[0]["pixels"]), rows=rows,
                **{key: summarize(rows, key) for key in MODELS})


def run(root, dest):
    import cv2
    import onnxruntime as ort
    from generic_agents import smoke_detector
    from scripts.fire_bench import PRIMARY, SECONDARY

    cv2.setNumThreads(1)
    pair = smoke_detector.SmokeDetector(os.environ["GA_SMOKE_PRIMARY_ONNX"],
                                        os.environ["GA_SMOKE_SECONDARY_ONNX"],
                                        primary_sha256=PRIMARY, secondary_sha256=SECONDARY)
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    plan = dict(source=SOURCE, downloads=DOWNLOADS, archives=ARCHIVES,
                credit="Center for Wildfire Research, University of Split, FESB",
                code=digest(Path(__file__).read_bytes()),
                detector=digest(Path(smoke_detector.__file__).read_bytes()),
                weights=[PRIMARY, SECONDARY], threshold=THRESHOLD, engine=ort.__version__,
                opencv=cv2.__version__, camera_time=None, event_ids=None,
                usage="offline_archive_only", input="native_full_frame_top1")
    pin = seal(dest / "plan.json", plan)
    predictions, seen, manifest = {}, set(), {}
    for name in ARCHIVES:
        path = dest / (name + ".json")
        receipt = dest / (name + ".sha256")
        if receipt.exists():
            raw = path.read_bytes()
            if receipt.read_text() != json.dumps(digest(raw)):
                raise ValueError("断点文件校验失败")
            saved = json.loads(raw)
            if saved["plan"] != pin or saved["archive"] != name:
                raise ValueError("断点来源不符")
            output = saved["rows"]
            hashes = {row["raw_pixels"] for row in output}
            if len(hashes) != len(output) or seen.intersection(hashes):
                raise ValueError("断点存在重复画面")
            seen.update(hashes)
        else:
            output = infer(pair, root, name, seen)
        sha = seal(path, dict(plan=pin, archive=name, rows=output))
        seal(receipt, sha)
        manifest[name] = sha
        predictions[name] = output
    # Seal every prediction before decoding any labels.
    frozen = seal(dest / "locked.json", dict(plan=pin, predictions=manifest))
    summary = {}
    for name, output in predictions.items():
        result = score(root, name, output)
        result["scores_sha256"] = seal(dest / (name + ".scores.json"), result.pop("rows"))
        summary[name] = result
    sha = seal(dest / "report.json", dict(locked=frozen, archives=summary))
    print(f"核对完成，共 {len(seen)} 帧，报告 SHA-256 {sha}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    run(args.source, args.output)
