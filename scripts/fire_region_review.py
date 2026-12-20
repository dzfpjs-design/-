"""Offline side-by-side inspection of the opened first-minute pictures. No field write path."""

from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import sys
from urllib.parse import quote

from scripts import fire_region_audit as audit, fire_region_burden as burden
from scripts import fire_region_ceiling as ceiling, fire_region_score as score
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze, publish, private_folder

assess = audit.study.assess


def photo(root, target, path, key):
    file = (root / path).resolve(strict=True)
    check(file.is_relative_to(root.resolve(strict=True)) and file.suffix.lower() in {".jpg", ".jpeg", ".png"})
    read(file, key)
    return quote(os.path.relpath(file, target.resolve(strict=True)), safe="/")


def locate(box, labels):
    return dict(box=box, ok=assess.matches(box, labels)["iou50"])


def classify(frames):
    """A hit needs the label and the chosen box on the very same exposure."""
    check(bool(frames) and all(0 <= x["time"] <= 60 for x in frames))
    check(all(a["time"] < b["time"] for a, b in zip(frames, frames[1:])))
    a, b = [any(f[m]["ok"] for f in frames) for m in ("square", "wide")]
    return "retained" if a and b else "losses" if a else "gains" if b else "neither"


def measures(rows, modes=("square", "wide")):
    results = {}
    for mode in modes:
        times = []
        prompts = []
        for row in rows:
            sent = [f for f in row["frames"] if f[mode]["box"] is not None]
            prompts.append(bool(sent) and sent[0][mode]["ok"])
            times.append(next((f["time"] for f in sent if f[mode]["ok"]), None))
        results[mode] = dict(total=len(rows), accurate=sum(t is not None for t in times),
                             first_correct=sum(prompts), immediate=times.count(0),
                             at_limit=times.count(60))
    return results


def build(root, previous, target):
    private_folder(target)
    data = json.loads(read(target / "位置追溯.json", ceiling.DETAIL))
    standard = json.loads(read(target / "区域比较.json", audit.REPORT))
    comparison = json.loads(read(target / "宽幅对照.json", burden.REPORT))
    predicted = json.loads(read(target / "宽幅预测.json", comparison["prediction"]))
    check(not any(x["field_evidence"] or x["acceptance"] for x in (data, standard, comparison, predicted)))
    check(data["report"] == audit.REPORT and predicted["calibration"] == standard["plan"])
    factors = json.loads(read(target / "分辨率对照.json", score.FACTOR))
    check(not factors["field_evidence"] and not factors["acceptance"] and factors["reference"] == burden.REPORT)
    more = {}
    for name, item in factors["results"].items():
        batch = json.loads(read(target / "分辨率对照" / (name + ".json"), item["prediction"]))
        check(batch["recipe"] == standard["plan"] and batch["rows"].keys() == predicted["rows"].keys())
        more[name] = batch["rows"]
    paths = burden.wide.replay.inputs(root, previous)["reset"]
    sites = {r["site"] for part in ("train", "valid") for r in assess.fit_rows(root, part)}
    old = {}
    for part in assess.infer.PARTS[:-1]:
        for row in assess.opened(root, assess.SOURCES[part][1]):
            old[row["digest"]] = row["site"] not in sites
    cases, seen = [], set()
    for g in data["groups"]:
        frames = []
        for item in g["frames"]:
            key = item["key"]
            check(key not in seen and g["outside"] == old[key] and item["boxes"])
            seen.add(key)
            selected = item["selected"]
            frames.append(dict(
                url=photo(root, target, paths[key], key), time=item["seconds"], truth=item["boxes"],
                square=locate(selected["ranked"], item["boxes"]),
                wide=locate(selected["current"] or predicted["rows"][key]["ranked"], item["boxes"])))
            for name, outputs in more.items():
                frames[-1][name] = locate(selected["current"] or outputs[key]["ranked"], item["boxes"])
        small = max((u-x)*(v-y) for x, y, u, v in frames[0]["truth"]) <= .001
        cases.append(dict(site=g["site"], date=g["date"], outside=g["outside"], frames=frames, small=small,
                          change=classify(frames), stage=g["stage"]))
    counts = {name: sum(r["change"] == name for r in cases)
              for name in ("retained", "gains", "losses", "neither")}
    check(len(seen) == 94 and len(cases) == 50 and counts == comparison["results"]["ranked"]["comparison"])
    modes = ("square", "wide", *more)
    metrics = dict(all=measures(cases, modes), outside=measures([r for r in cases if r["outside"]], modes),
                   small=measures([r for r in cases if r["small"]], modes),
                   larger=measures([r for r in cases if not r["small"]], modes))
    for name, item in factors["results"].items():
        check(metrics["all"][name]["first_correct"] == item["timing"]["first_correct"])
        check(metrics["all"][name]["accurate"] == item["counts"]["all"]["iou50"])
        check(metrics["outside"][name]["accurate"] == item["counts"]["new_site"]["iou50"])
    for k, tag in (("all", "all"), ("outside", "new_site")):
        check(metrics[k]["square"]["accurate"] == standard["methods"]["ranked"]["minute"][tag]["iou50"])
        check(metrics[k]["wide"]["accurate"] == comparison["results"]["ranked"]["counts"][tag]["iou50"])
    check(metrics["all"]["wide"]["first_correct"] == comparison["results"]["ranked"]["first_correct"])
    check(metrics["all"]["square"]["first_correct"] == standard["methods"]["ranked"]["attention"]["total"]["first_correct"])
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    check(template.count("{{CASES}}") == 1)
    page = template.replace("{{CASES}}", escape(json.dumps(cases, ensure_ascii=False), quote=False)).encode()
    output = target / "首烟四组对照.html"
    try:
        publish(output, page)
    except FileExistsError:
        read(output, sha256(page).hexdigest())
    return freeze(target / "首烟四组对照.json", dict(
        html=sha256(page).hexdigest(), audit=ceiling.DETAIL, transfer=burden.REPORT,
        metrics=metrics, square_wide_changes=counts, matched_site_assignment=len(seen), factor=score.FACTOR,
        field_evidence=False, acceptance=False, independent_incidents=None))


if __name__ == "__main__":
    os.umask(0o077)
    print(build(*map(Path, sys.argv[1:])))
