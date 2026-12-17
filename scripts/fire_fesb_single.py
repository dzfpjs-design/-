"""Single-crop diagnostic for the archived FESB frames. No camera history or alerts."""
import argparse
from inspect import getsource
import json
import math
import os
from pathlib import Path
from time import perf_counter_ns

from scripts import fire_fesb as base, fire_fesb_crops as prior, fire_single_crop as rule


def propose(prediction):
    primary, box = prediction["primary"]
    secondary, other = prediction["secondary"]
    return rule.propose(dict(primary_or_review=primary >= base.THRESHOLD,
                             yolo11n=primary, box=box, yolov8s=secondary, second_box=other))


def inputs(source, baseline):
    """Read pinned full-frame scores in archive order without decoding any labels."""
    report = prior.checked(baseline/"report.json", prior.BASELINE)
    locked = prior.checked(baseline/"locked.json", report["locked"])
    plan = prior.checked(baseline/"plan.json", locked["plan"])
    records = []
    for name in base.ARCHIVES:
        rows = prior.checked(baseline/(name+".json"), locked["predictions"][name])["rows"]
        for (n, raw, bmp), pred in zip(base.archive(source, name), rows, strict=True):
            if (n, base.digest(raw), base.digest(bmp)) != (pred["frame"], pred["jpeg"], pred["bmp"]):
                raise ValueError("全幅预测与原始档案不符")
            records.append((name, pred, propose(pred), raw, bmp))
    return plan, records


def infer(raw, raw_hash, lead, primary):
    from generic_agents.smoke_detector import _decode
    start = perf_counter_ns()
    image = _decode(raw)
    h, w = image.shape[:2]
    if (h, w) != base.SHAPE or base.digest(image.tobytes()) != raw_hash:
        raise ValueError("原始画面校验失败")
    region = rule.window(lead, w, h)
    x, y, rw, rh = region
    before = perf_counter_ns()
    score, box = primary(image[y:y+rh, x:x+rw].copy())
    if not 0 <= score <= 1:
        raise ValueError("分数无效")
    response = dict(score=score, box=rule.project((w, h), region, box))
    end = perf_counter_ns()
    return dict(**response, region=region, inference_ns=end-before, elapsed_ns=end-start)


def checkpoint(path, key, raw, primary):
    if path.exists():
        saved = json.loads(path.read_bytes())
    else:
        response = infer(raw, key["pixels"], key["lead"], primary)
        payload = dict(key=key, response=response)
        saved = dict(payload=payload, check=base.digest(json.dumps(
            payload, sort_keys=True, allow_nan=False).encode()))
    payload = saved["payload"]
    if (payload["key"] != key or saved["check"] != base.digest(json.dumps(
            payload, sort_keys=True, allow_nan=False).encode())):
        raise ValueError("补查断点与计划不符")
    return payload["response"], base.seal(path, saved)


def compare(mask, full, lead, response):
    if (lead is None) != (response is None):
        raise ValueError("补查数量不匹配")
    pre = base.locate(mask, *full)
    if pre["response"] and lead is not None:
        raise ValueError("已过线画面不得补查")
    accepted = bool(lead is not None and rule.accepted(lead, response))
    after = base.locate(mask, response["score"], response["box"]) if accepted else None
    center = pre["response"] and pre["center"]
    return dict(marked=bool(mask.any()), full=pre["response"], full_center=center,
                proposed=lead is not None, accepted=accepted,
                union=pre["response"] or accepted, union_center=center or (accepted and after["center"]),
                crop_boxes=int(accepted), crop_center=int(accepted and after["center"]),
                crop_overlap=int(accepted and after["overlap"] > 0))


def summarize(rows):
    return dict(**prior.summarize(rows), calls=sum(r["proposed"] for r in rows),
                unmarked_calls=sum(r["proposed"] and not r["marked"] for r in rows))


def cost(responses, total):
    times = sorted(r["elapsed_ns"] for r in responses)
    model = sum(r["inference_ns"] for r in responses)
    return dict(calls=len(times), elapsed_ns=sum(times), inference_ns=model,
                mean_extra_ns=sum(times)/total, mean_inference_ns=model/total,
                p95_call_ns=times[math.ceil(.95*len(times))-1] if times else None)


def run(source, baseline):
    import cv2
    import onnxruntime as ort
    from generic_agents import smoke_detector, smoke_sequence

    old, frames = inputs(source, baseline)
    if (old["opencv"], old["engine"], old["weights"], old["detector"], old["code"]) != (
        cv2.__version__, ort.__version__, [rule.PRIMARY, rule.SECONDARY],
        base.digest(Path(smoke_detector.__file__).read_bytes()), base.digest(Path(base.__file__).read_bytes())
    ) or old["threshold"] != base.THRESHOLD:
        raise ValueError("基线版本不符")
    out = baseline/"single"
    out.mkdir(mode=0o700, exist_ok=True)
    proposals = [(n, pred["frame"], pred["jpeg"], lead)
                 for n, pred, lead, _, _ in frames if lead is not None]
    rules = (rule.propose, rule.window, rule.project, rule.accepted,
             smoke_sequence._aligned, smoke_sequence._box, prior.summarize)
    pin = base.seal(out/"plan.json", dict(
        baseline=prior.BASELINE, code=base.digest(Path(__file__).read_bytes()),
        rules=base.digest("".join(map(getsource, rules)).encode()), proposals=proposals,
        workers=1, history=False, primary_or_review="primary>=0.50", usage="diagnostic_only",
        metrics="earliest center, marked and unmarked responses, crop centers, runtime cost"))
    cv2.setNumThreads(1)
    primary = smoke_detector._Detector(os.environ["GA_SMOKE_PRIMARY_ONNX"], 1280, rule.PRIMARY)
    responses, pins = {}, {}
    for name, pred, lead, raw, _ in frames:
        if lead is None:
            continue
        path = out / f"{name}-{pred['frame']:04d}.json"
        key = dict(plan=pin, jpeg=pred["jpeg"], pixels=pred["raw_pixels"], lead=list(lead))
        responses[pred["jpeg"]], pins[path.name] = checkpoint(path, key, raw, primary)
    frozen = base.seal(out/"locked.json", dict(plan=pin, predictions=pins))
    groups = {name: [] for name in base.ARCHIVES}
    for name, pred, lead, _, bmp in frames:
        metrics = compare(base.truth(bmp), pred["primary"], lead, responses.get(pred["jpeg"]))
        groups[name].append(dict(frame=pred["frame"], **metrics))
    stats = {n: dict(**summarize(rows), rows=base.seal(out/(n+".scores.json"), rows))
             for n, rows in groups.items()}
    summary = dict(locked=frozen, archives=stats, cost=cost(responses.values(), len(frames)))
    return base.seal(out/"report.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("baseline", type=Path)
    args = parser.parse_args()
    print("单次裁剪对照完成，报告 SHA-256", run(args.source, args.baseline))
