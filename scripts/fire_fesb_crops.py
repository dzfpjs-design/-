"""One prospective FESB crop comparison on previously inspected archives."""

import argparse
import concurrent.futures as futures
import json
import math
import os
from pathlib import Path
from time import perf_counter_ns

from scripts import fire_fesb as base

BASELINE = "ec4c787e3238d4eb222e99c3ec67cb4a920c624aee743c0f2af3987b8f4aeedc"
WORKERS = 4


def project(box, region):
    """Invert the native crop in normalized full-frame coordinates."""
    x, y, w, h = region
    h0, w0 = base.SHAPE
    l, t, r, b = box
    if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
        raise ValueError("裁剪框坐标无效")
    return [(x+l*w)/w0, (y+t*h)/h0, (x+r*w)/w0, (y+b*h)/h0]


def infer(img, regions, detector):
    out = []
    for x, y, w, h in regions:
        score, box = detector(img[y:y+h, x:x+w].copy())
        if not 0 <= score <= 1 or (score >= base.THRESHOLD and box is None):
            raise ValueError("裁剪分数或框无效")
        out.append([score, project(box, (x, y, w, h)) if box is not None else None])
    return out


def initialize():
    import cv2
    from generic_agents.smoke_detector import _Detector
    from scripts.fire_bench import PRIMARY
    global primary
    cv2.setNumThreads(1)
    primary = _Detector(os.environ["GA_SMOKE_PRIMARY_ONNX"], 1280, PRIMARY)


def predict(job):
    from generic_agents.smoke_detector import _decode
    path, raw, key, regions = job
    receipt = path.with_suffix(".sha256")
    if receipt.exists():
        data = path.read_bytes()
        if receipt.read_text() != json.dumps(base.digest(data)):
            raise ValueError("切片断点摘要不符")
        value = json.loads(data)
        if value["key"] != key or len(value["crops"]) != 6:
            raise ValueError("切片断点来源不符")
    else:
        img = _decode(raw)
        if base.digest(img.tobytes()) != key["raw_pixels"]:
            raise ValueError("解码结果与原始全幅不同")
        start = perf_counter_ns()
        crops = infer(img, regions, primary)
        value = dict(key=key, crops=crops, elapsed_ns=perf_counter_ns()-start)
        if path.exists():
            old = json.loads(path.read_bytes())
            if old["key"] != key or old["crops"] != crops:
                raise ValueError("中断后复算不符")
            value = old
    pin = base.seal(path, value)
    base.seal(receipt, pin)
    return pin


def compare(mask, full, crops):
    if len(crops) != 6:
        raise ValueError("缺少裁剪结果")
    pre = base.locate(mask, *full)
    boxes = [base.locate(mask, score, box) for score, box in crops]
    passed = [b for b in boxes if b["response"]]
    located = [b for b in passed if b["center"]]
    marked = bool(mask.any())
    prev_center = pre["response"] and pre["center"]
    return dict(marked=marked, full=pre["response"], full_center=prev_center,
                union=pre["response"] or bool(passed), union_center=prev_center or bool(located),
                crop_boxes=len(passed), crop_center=len(located),
                crop_overlap=sum(b["overlap"] > 0 for b in passed))


def summarize(rows):
    marked = [r for r in rows if r["marked"]]
    negative = [r for r in rows if not r["marked"]]
    summary = dict(marked=len(marked), unmarked=len(negative),
                   first_marked=marked[0]["frame"] if marked else None)
    for k in ("full", "full_center", "union", "union_center"):
        indices = [r["frame"] for r in marked if r[k]]
        summary[k] = len(indices)
        summary[k+"_first"] = indices[0] if indices else None
    for k in ("full", "union"):
        summary[k+"_negative"] = sum(r[k] for r in negative)
    for k in ("crop_boxes", "crop_center", "crop_overlap"):
        summary[k] = sum(r[k] for r in marked)
    summary["negative_crop_boxes"] = sum(r["crop_boxes"] for r in negative)
    return summary


def checked(path, pin):
    data = path.read_bytes()
    if base.digest(data) != pin:
        raise ValueError(f"对照来源不符 {path.name}")
    return json.loads(data)


def run(source, baseline, dest):
    import cv2
    import onnxruntime as ort
    from generic_agents import smoke_fixed_view, smoke_detector
    from scripts.fire_bench import PRIMARY
    report = checked(baseline/"report.json", BASELINE)
    locked = checked(baseline/"locked.json", report["locked"])
    old = checked(baseline/"plan.json", locked["plan"])
    if (old["opencv"], old["engine"], old["weights"][0], old["detector"], old["code"]) != (
        cv2.__version__, ort.__version__, PRIMARY, base.digest(Path(smoke_detector.__file__).read_bytes()),
        base.digest(Path(base.__file__).read_bytes())
    ) or base.THRESHOLD != old["threshold"]:
        raise ValueError("全幅基线版本不符")
    regions = list(smoke_fixed_view._crops(*base.SHAPE[::-1]))
    if len(regions) != 6 or len(set(regions)) != 6:
        raise ValueError("裁剪布局不符")
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    plan = dict(baseline=BASELINE, threshold=base.THRESHOLD, regions=regions, primary=PRIMARY,
                code=base.digest(Path(__file__).read_bytes()), workers=WORKERS,
                usage="diagnostic_not_holdout", metrics="marked response, center, unmarked response, cost",
                rule="full top1 union six raw mapped top1 boxes; score>=0.50; no temporal or area filter")
    pin = base.seal(dest/"plan.json", plan)
    jobs, inputs = [], {}
    for name in base.ARCHIVES:
        full = checked(baseline/(name+".json"), locked["predictions"][name])["rows"]
        inputs[name] = []
        for (n, raw, bmp), pred in zip(base.archive(source, name), full, strict=True):
            if (n, base.digest(raw), base.digest(bmp)) != (pred["frame"], pred["jpeg"], pred["bmp"]):
                raise ValueError("全幅与分割不符")
            path = dest / f"{name}-{n:04d}.json"
            key = dict(plan=pin, archive=name, frame=n, raw_pixels=pred["raw_pixels"])
            jobs.append((path, raw, key, regions))
            inputs[name].append((n, path, pred["primary"], bmp))
    with futures.ProcessPoolExecutor(max_workers=WORKERS, initializer=initialize) as pool:
        pins = dict(zip((j[0].name for j in jobs), pool.map(predict, jobs), strict=True))
    frozen = base.seal(dest/"locked.json", dict(plan=pin, predictions=pins))
    stats, elapsed = {}, []
    for name, records in inputs.items():
        rows = []
        for n, path, full, bmp in records:
            value = checked(path, pins[path.name])
            elapsed.append(value["elapsed_ns"])
            rows.append(dict(frame=n, **compare(base.truth(bmp), full, value["crops"])))
        stats[name] = dict(**summarize(rows), rows=base.seal(dest/(name+".scores.json"), rows))
    elapsed.sort()
    cost = dict(calls=len(elapsed)*6, total_worker_ns=sum(elapsed),
                median_frame_ns=(elapsed[len(elapsed)//2-1]+elapsed[len(elapsed)//2])/2,
                p95_frame_ns=elapsed[math.ceil(.95*len(elapsed))-1])
    sha = base.seal(dest/"report.json", dict(archives=stats, locked=frozen, cost=cost))
    print(f"对照核对完成，共 {len(elapsed)} 帧。报告 SHA-256 {sha}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "baseline", "output"):
        cli.add_argument(key, type=Path)
    args = cli.parse_args()
    run(args.source, args.baseline, args.output)
