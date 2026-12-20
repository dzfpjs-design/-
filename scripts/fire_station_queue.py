"""Compare full CPU decisions against replay, then assemble a private equal-budget review page."""

from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import sys

import numpy as np

from scripts import fire_station_runtime as runtime
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze, publish, private_folder

study = runtime.evaluation
BUNDLE = "ae17d4a96ffac366b5f09b23756a2dddb0e91d828412fe0975dac6e96af0b1de"


def compare(expected, outputs):
    """Check emitted decisions separately from low-confidence ranking changes."""
    changes, different, scores = [], [], []
    for k, raw in outputs.items():
        p = expected["rows"][k]
        check((raw is None) == (p is None))
        if not p:
            continue
        if raw["before"] != p["before"]:
            different.append(k)
        cutoff = expected["cuts"]["strict"]["limit"]
        check(raw["prompt"] == (raw["score"] > cutoff))
        if (raw["before"] if raw["prompt"] else None) != (p["before"] if p["score"] > cutoff else None):
            changes.append(k)
        scores.append(abs(p["score"] - raw["score"]))
    return dict(alerts=changes, all_boxes=different, max_score_delta=max(scores, default=0.))


def audit(root, original, patches, target, token):
    report = json.loads(read(target / "多站复测.json", runtime.REPORT))
    check(not report["deploy"] and not report["acceptance"] and not report["field_evidence"])
    expected = study.route(target, patches, report["forecasts"])
    folder = target / "逐图复核"
    index = json.loads(read(folder / "index.json", token))
    plan = json.loads(read(folder / "plan.json", index["plan"]))
    check(index["resumed"] == 24 and index["corrupt_input_retry"] and plan["model"] == BUNDLE)
    check(plan["keys"] == sorted(index["ids"]) and len(index["ids"]) == 1502)
    labels = {k: v for k, _, v in study.assess.france.references(root)}
    current = json.loads(read(original / "同日起点复测/原模型/baseline.json", study.assess.BASELINE))["rows"]
    stored, duration = {}, []
    for k, pin in index["ids"].items():
        check(len(k) == 64 and all(v in "0123456789abcdef" for v in k))
        row = json.loads(read(folder/(k+".json"), pin))
        check(row["plan"] == index["plan"] and row["key"] == k and set(row["outputs"]) == set(runtime.MODES))
        stored[k] = row["outputs"]
        duration.append(row["ms"])
    check(labels.keys() <= stored.keys() and min(duration) > 0 and np.isfinite(duration).all())
    comparisons, queues = {}, {}
    for name in runtime.MODES:
        answers = {k: v[name] for k, v in stored.items()}
        summary = compare(expected[name], answers)
        summaries = {}
        for cap in (12, 25, 48):
            batch = study.queue(answers, labels, current, cap)
            prior = report["ranked"][name][str(cap)]
            summaries[str(cap)] = dict(**batch, identical=batch == prior,
                                       same_members={r["key"] for r in batch["rows"]} ==
                                       {r["key"] for r in prior["rows"]})
        comparisons[name] = summary
        queues[name] = summaries
        print(name, len(summary["alerts"]), len(summary["all_boxes"]),
              [v["identical"] for v in summaries.values()], flush=True)
    return freeze(target/"原图比对.json", dict(
        reference=runtime.REPORT, source=token, bundle=BUNDLE, outputs=comparisons, queues=queues,
        threads=plan["workers"], count=len(stored), median=float(np.median(duration)),
        p95=float(np.percentile(duration, 95)), field_evidence=False, acceptance=False, deploy=False))


def decision_effects(expected, outputs, labels):
    """A changed box is recorded even if the prompt and the localization verdict agree."""
    threshold = expected["cuts"]["strict"]["limit"]
    changed = []
    for key, actual in outputs.items():
        prior = expected["rows"][key]
        check((actual is None) == (prior is None))
        if not prior:
            continue
        left = prior["before"] if prior["score"] > threshold else None
        right = actual["before"] if actual["prompt"] else None
        if left == right:
            continue
        marks = labels.get(key)
        def overlap(box):
            return max(study.fit.base.data.pair.iou(box, mark) for mark in marks) if box and marks else None
        a, b = overlap(left), overlap(right)
        changed.append(dict(
            key=key, prompt_changed=(left is None) != (right is None), prior_iou=a, cpu_iou=b,
            localization_changed=(bool(a and a >= .5) != bool(b and b >= .5)) if marks else None))
    return changed


def inspect(root, patches, target, token):
    prior = json.loads(read(target/"原图比对.json", token))
    check(prior["reference"] == runtime.REPORT and prior["bundle"] == BUNDLE)
    source = json.loads(read(target/"多站复测.json", runtime.REPORT))
    expected = study.route(target, patches, source["forecasts"])
    folder = target/"逐图复核"
    ids = json.loads(read(folder/"index.json", prior["source"]))["ids"]
    labels = {k: marks for k, _, marks in study.assess.france.references(root)}
    for clip in study.assess.compare.history_labels(root).values():
        for _, marks, k in clip["frames"].values():
            if k in ids:
                labels[k] = marks
    raw = {k: json.loads(read(folder/(k+".json"), pin))["outputs"] for k, pin in ids.items()}
    changes = {}
    for name in runtime.MODES:
        result = decision_effects(expected[name], {k: r[name] for k, r in raw.items()}, labels)
        check([r["key"] for r in result] == prior["outputs"][name]["alerts"])
        changes[name] = result
    return freeze(target/"输入一致性.json", dict(source=token, changes=changes,
                                              field_evidence=False, acceptance=False))


def build(root, previous, target, token):
    private_folder(target)
    check_data = json.loads(read(target/"原图比对.json", token))
    check(check_data["reference"] == runtime.REPORT and not check_data["field_evidence"] and
          not check_data["acceptance"] and not check_data["deploy"])
    images = study.assess.replay.inputs(root, previous)["france"]
    labels = {k: v for k, _, v in study.assess.france.references(root)}
    payload, catalog = {}, {}
    for name, batches in check_data["queues"].items():
        batch = batches["48"]["rows"]
        check(all(batch[:int(n)] == v["rows"] for n, v in batches.items()))
        payload[name] = []
        for row in batch:
            k = row["key"]
            check(labels[k] is not None)
            if k not in catalog:
                catalog[k] = dict(url=study.audit.review.photo(root, target, images[k], k),
                                  boxes=labels[k], id=len(catalog))
            payload[name].append(dict(id=catalog[k]["id"], status=row["category"], box=row["box"]))
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    check(template.count("{{RECORDS}}") == 1)
    data = escape(json.dumps(dict(catalog=list(catalog.values()), methods=payload)), quote=False)
    page = template.replace("{{RECORDS}}", data).encode()
    path = target / "同等复核量对照.html"
    if path.exists():
        check(not path.is_symlink() and path.read_bytes() == page)
    else:
        publish(path, page)
    return freeze(target/"队列复核.json", dict(source=token, images=len(catalog),
                                             page=sha256(page).hexdigest(), acceptance=False, field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    check(sys.argv[1] in ("audit", "page", "inspect"))
    if sys.argv[1] == "audit":
        print(audit(*map(Path, sys.argv[2:6]), sys.argv[6]))
    elif sys.argv[1] == "inspect":
        print(inspect(*map(Path, sys.argv[2:5]), sys.argv[5]))
    else:
        print(build(*map(Path, sys.argv[2:5]), sys.argv[5]))
