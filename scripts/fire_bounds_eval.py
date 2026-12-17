"""Freeze all per-frame predictions before joining labels. No live model or device access."""

import argparse
from pathlib import Path

import cv2
import numpy as np
import torch
from scripts import fire_bounds_model as net
from scripts import fire_bounds_train as trainer
from scripts.fire_focus_scan import source, pin, data, WATCH, CLEAR, EXTRA
from scripts.fire_focus_eval import reference, spans, TRUTH
from scripts.fire_onset import lock, read, require
from scripts.fire_onset_score import PINS
from scripts.fire_plume_policy import LABELS
from scripts.fire_plume_results import assess, join

PARTS = ("timeline", "fresh", "extra", "watch", "clear")
# Fixed on the two development cameras before opening evaluation outcomes.
RELATIVE_UNCERTAINTY = 0.35
SCORED = ("dual", "previous", "plain", "guarded")


def load(dest, device):
    work = dest / "fit"
    recipe = read(work / "recipe.json")
    best = read(work / "frozen.json")
    path = work / best["weights"]
    require(
        best["run"] == pin(recipe)
        and path.resolve().is_relative_to(work.resolve())
        and best["sha"] == data.file_sha(path)
        and recipe["net"] == data.file_sha(Path(net.__file__))
        and recipe["code"] == data.file_sha(Path(trainer.__file__)),
        "Changed training source or weights",
    )
    for part in ("train", "valid"):
        require(recipe["inputs"][part] == pin(read(dest / part / "ready.json")), "Changed input cache")
    model = net.Bounds()
    model.load_state_dict(torch.load(path, map_location="cpu", weights_only=True))
    model.to(device).eval()
    protocol = dict(
        recipe=best["run"],
        weights=best["sha"],
        limit=best["metrics"]["limit"],
        relative=RELATIVE_UNCERTAINTY,
        code=data.file_sha(Path(__file__)),
        device=device,
    )
    lock(dest / "decision-rule.json", protocol)
    return model, protocol


@torch.inference_mode()
def outputs(model, x, device):
    ans = []
    for i in range(0, len(x), 96):
        score, logits, _ = model(net.batch(x[i : i + 96], device))
        edges = net.decode(logits)
        axis = (torch.arange(net.N, device=device, dtype=torch.float32) + 0.5) / net.N
        var = ((axis - edges.unsqueeze(-1)).square() * logits.softmax(-1)).sum(-1)
        side = (edges[:, 2:] - edges[:, :2]).mean(-1).clamp_min(0.01)
        dispersion = var.sqrt().mean(-1) / side
        block = torch.cat([score[:, None], edges, dispersion[:, None]], dim=1).cpu().numpy()
        require(np.isfinite(block).all(), "Invalid inference")
        ans.extend(block.tolist())
    return ans


def prediction(info, iterator, rule):
    ordered = []
    for p in info["peaks"]:
        raw = next(iterator)
        v = trainer.merge(p, raw[:5])
        if v:
            ordered.append(dict(**v, relative=raw[5], original=p["box"]))
    ordered.sort(key=lambda x: x["score"], reverse=True)
    best = ordered[0] if ordered and ordered[0]["score"] > rule["limit"] else None
    return dict(
        group=info["group"],
        stamp=info["stamp"],
        key=info["key"],
        state=info["state"],
        candidates=ordered,
        plain=best["box"] if best else None,
        guarded=best["box"] if best and best["relative"] <= rule["relative"] else None,
    )


def predict(root, dest, part, model, rule):
    path = dest / part / "bounds.json"
    signature = pin(dict(rule=rule, inputs=read(dest / part / "ready.json")))
    if path.exists():
        packet = read(path)
        require(
            packet["signature"] == signature and packet["sha"] == pin(packet["records"]),
            "Changed forecasts",
        )
        return packet["sha"]
    pending = []
    records = []

    def flush():
        batches = [b for _, b in pending if b is not None]
        values = iter(outputs(model, np.concatenate(batches), rule["device"]) if batches else [])
        records.extend(prediction(z, values, rule) for z, _ in pending)
        require(next(values, None) is None, "Unmatched predictions")
        pending.clear()

    for item in trainer.focus.patches(root, dest, part):
        pending.append(item)
        if len(pending) >= 32:
            flush()
    flush()
    indexed = {r["key"]: r for r in records}
    inputs = source(root, part)[1]
    require(len(inputs) == len(indexed) == len(records), "Unmatched images")
    records = [indexed[x["digest"]] for x in inputs]
    digest = pin(records)
    lock(path, dict(sha=digest, signature=signature, records=records))
    return digest


def baseline(root, part):
    if part == "timeline":
        return read(root / "烟羽专用训练/history/test.baseline.json", PINS["base"])
    if part == "fresh":
        obj = read(root / "微弱烟羽定位/decisions.json")
        require(obj["sha"] == pin(obj["records"]), "Changed archive forecast")
        return obj["records"]
    return reference(
        root / "烟羽局部复核/locked", part, {"watch": WATCH, "clear": CLEAR, "extra": EXTRA}[part]
    )


def combine(item, existing, old):
    require(
        all(item[k] == existing[k] == old[k] for k in ("key", "group", "stamp")), "Wrong event or image"
    )
    return dict(
        key=item["key"],
        group=item["group"],
        stamp=item["stamp"],
        state=item["state"],
        alarm=existing.get("alarm"),
        review=existing.get("review"),
        dual=existing["dual"],
        previous=existing["dual"] or old["local"],
        plain=existing["dual"] or item["plain"],
        guarded=existing["dual"] or item["guarded"],
    )


def evaluate(root, dest):
    signatures = read(dest / "forecasts.json")
    require(set(signatures) == set(PARTS), "All predictions must be sealed before scoring")
    train, validation = trainer.inputs(root)
    known = {x["site"] for x in train + validation} | {"mw"}
    dates = {x["group"][:8] for x in train + validation}
    seen = {x["digest"] for x in train + validation}
    report = {}
    for part in PARTS:
        packet = read(dest / part / "bounds.json")
        require(signatures[part] == packet["sha"] == pin(packet["records"]), "Changed predictions")
        images = source(root, part)[1]
        require(
            not seen.intersection(x["digest"] for x in images)
            and not dates.intersection(x["group"][:8] for x in images),
            "Date or frame leakage",
        )
        seen.update(x["digest"] for x in images)
        dates.update(x["group"][:8] for x in images)
        ref = baseline(root, part)
        old = read(root / "烟羽局部复核/locked" / part / "locations.json")
        require(old["sha"] == pin(old["records"]), "Changed previous comparison")
        merged = [combine(*t) for t in zip(packet["records"], ref, old["records"], strict=True)]
        require(
            all(
                x["key"] == y["digest"] and x["stamp"] == y["stamp"] and x["group"] == y["group"]
                for x, y in zip(merged, images, strict=True)
            ),
            "Mismatched metadata",
        )
        lock(dest / part / "supplements.json", merged)
        if part in ("watch", "clear"):

            def count(k):
                runs = spans(merged, k)
                return dict(frames=sum(x["frames"] for x in runs), runs=len(runs))

            report[part] = {k: count(k) for k in ("alarm", "review", *SCORED)}
        else:
            if part == "timeline":
                truth = images
            elif part == "fresh":
                truth = read(root / "新增序列/hpwren/truth/labels.json", LABELS)
            else:
                truth = read(root / "首分钟补标/extra/truth/labels.json", TRUTH)
            completed = join(merged, truth)
            outside = [x for x, y in zip(completed, images, strict=True) if y["site"] not in known]
            report[part] = dict(
                all={k: assess(completed, k) for k in SCORED},
                site_separate={k: assess(outside, k) for k in SCORED},
            )
    lock(dest / "scores.json", report)
    return report


def run(root, dest, device):
    torch.set_num_threads(1)
    cv2.setNumThreads(1)
    model, rule = load(dest, device)
    digests = {}
    for part in PARTS:
        digests[part] = predict(root, dest, part, model, rule)
        print(part, "sealed", flush=True)
    lock(dest / "forecasts.json", digests)
    scores = evaluate(root, dest)
    for part in PARTS:
        row = scores[part]
        print(
            part,
            {k: [v["early_hit"], v["hit"], v["prior"]] for k, v in row["all"].items()}
            if "all" in row
            else row,
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("dest", type=Path)
    cli.add_argument("--device", default="mps", choices=["mps", "cpu"])
    args = cli.parse_args()
    run(args.root, args.dest, args.device)
