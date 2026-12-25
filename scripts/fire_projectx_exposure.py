"""Custodian-only cross-check of historical camera provenance. Never consumes smoke labels."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_followup import load
from scripts.fire_projectx_supplement import EXPOSURE, PLAN as EXTRA_PLAN
from scripts.fire_projectx_followup_clock import CLOCKS, proof
from scripts.fire_projectx_followup_views import PLAN, readings
from scripts.fire_projectx_hold import PLAN as GROUPS
from scripts.fire_projectx_hold_clock import clocks, inputs

# Independent pins for the published file inventory, the 40 received JPEGs,
# and the existing local validation sweep. No evaluation labels are needed.
NAMES = "18b3db3d61682752c2c9c72d3e864e8057755a178db1f650c778215844a63bea"
RECEIPTS = "89a5ff11dd63f5a734a139dda5ee8a951670936f14556949a8d88f6f5d13e5f6"
VALID = "65225c63f3f218d0e5a106971dadfb492e29a6bfe1249f502daaf70cceb80e60"
RUN = "8e651b715d458cacfc5390d93fc34c70c437301429e5687c3356dca85a55a90d"
SCORED = "b8d4ff3390afdfe311a823fd515aec55d87b623fc180d6e206c7583933ce4ce3"
SAMPLE = "e88c03a1ec1e68c6f48a7e7fdc931305597584604580ec56fdc635155158c231"


def title(text):
    """Normalized title equality is a warning, never a person, pixel or event ID."""
    return re.sub("[^a-z0-9]", "", text.lower())


def original(name):
    path = Path(name)
    check(len(path.parts) == 2 and path.parts[0] in ("train_images", "val_images")
          and path.suffix == ".jpg" and str(path) == name)
    token = title(re.sub(r"_(fr|ss)-?[0-9]+$", "", path.stem, flags=re.I))
    check(token)
    return token


def catalog(identity, public, plan):
    grouping = load(identity / "hold.json", GROUPS)
    meta = load(identity / "index.json", grouping["index_sha"])["metadata"]
    names = {row["clip"]: title(row["title"]) for row in meta}
    groups = grouping["groups"]
    members = [key for group in groups for key in group["clips"]]
    check(len(members) == len(names) == len(meta) == 490 and set(members) == names.keys())
    files = load(public / "v1-files-joined.json", NAMES)
    by_title = defaultdict(list)
    for path in files:
        if path.endswith(".jpg"):
            by_title[original(path)].append(path)
    windows = load(plan, PLAN)["clips"]
    # Extra same-place name from another title is a negative linkage control.
    chosen = {names[key] for key in windows}
    sample = {f: size for f, size in files.items() if f.endswith(".jpg")
              and (original(f) in chosen or "mogul" in f.lower())}
    return groups, names, by_title, windows, sample


def acquire(public, folder, sample, download=False):
    """Only the explicitly named public images. No training annotations or labels."""
    check(len(sample) == 47)
    freeze(folder / "files.json", sample)
    load(folder / "files.json", SAMPLE)
    if download:
        from scripts.fire_nemo_archive import record
        (folder / "train_images").mkdir(mode=0o700, exist_ok=True)
        private_folder(folder / "train_images")
        selected = []
        for name, size in sample.items():
            if name.startswith("train_images/"):
                check(re.fullmatch(r"train_images/[A-Za-z0-9_.-]+\.jpg", name))
                selected.append(record(folder, name, size))
        freeze(folder / "download.json", selected)
    payload = load(folder / "download.json", RECEIPTS)
    previous = load(public / "validation.json", VALID)
    check(previous["index"] == NAMES)
    files = {row["name"]: row for row in payload + previous["rows"]}
    check(sample.keys() <= files.keys())
    for name in sorted(sample):
        path = (folder if name.startswith("train_images/") else public) / name
        row = files[name]
        check(not path.is_symlink() and row["bytes"] == sample[name] == path.stat().st_size
              and row["size"] == [1920, 1080] and not path.parent.is_symlink())
        yield name, read(path, row["sha"])


def prepare(identity, public, plan, bank, folder, download=False):
    """Retain only verified clock cells for the independent second reader."""
    import numpy as np
    from PIL import Image

    private_folder(folder)
    sample = catalog(identity, public, plan)[-1]
    reader = clocks(inputs(bank)[2])[(13, 16, 20)]
    cells = folder / "cells"
    cells.mkdir(mode=0o700, exist_ok=True)
    private_folder(cells)
    result = []
    for index, (name, raw) in enumerate(acquire(public, folder, sample, download)):
        with Image.open(BytesIO(raw), formats=["JPEG"]) as frame:
            check(frame.size == (1920, 1080))
            strip = np.asarray(frame.crop((0, 1060, 1920, 1076)).convert("L"))
        found = reader.read(strip)
        check(found, "Unresolved display time")
        stamp, x = found
        key = f"{index:02}.png"
        pin = proof(cells / key, strip[:, x:x + 22 * 13])
        result.append(dict(name=name, cell=key, stamp=stamp, pin=pin))
    freeze(folder / "receipts.json", result)
    return result


def prior_validation(public):
    """Verify all input receipts and sealed batches without inspecting their predictions."""
    from scripts.fire_incident_units import WEIGHTS

    protocol = load(public / "protocol.json", RUN)
    previous = load(public / "validation.json", VALID)["rows"]
    batches = load(public / "predictions.json", SCORED)
    check(protocol["images"] == VALID and protocol["weights"][:2] == WEIGHTS[1:]
          and batches["plan"] == RUN)
    expected = {f"{i:04}.json": previous[i:i+8] for i in range(0, len(previous), 8)}
    check(expected.keys() == batches["blocks"].keys())
    for file, rows in expected.items():
        # Pins bind the exact files from the previous evaluation. No scores enter the join.
        block = load(public / "passes" / file, batches["blocks"][file])
        check(block["plan"] == RUN and [(v["file"], v["digest"]) for v in block["rows"]]
              == [(v["name"], v["sha"]) for v in rows])
    return {v["name"] for v in previous}


def times(keys, archive):
    meta = load(archive / "index.json", CLOCKS)
    result = {}
    for key, window in keys.items():
        pin = meta["records"][key]["sha256"]
        row = load(archive / (key + ".json"), pin)
        check(pin == window["clock"] and row["group"] == window["group"]
              and row["source"] == window["source"])
        lookup = defaultdict(list)
        for i, (index, _, stamp, _) in enumerate(row["frames"]):
            check(i == index)
            if stamp is not None:
                lookup[stamp].append(i)
        result[key] = lookup
    return result


def link(observations, second, windows, names, time_index):
    """Never use an exported FR number as a frame index or pick a closest time."""
    check(len(observations) == len(second) and {row["cell"] for row in observations} == second.keys())
    check(len(observations) == len({row["name"] for row in observations}))
    bindings = []
    for row in observations:
        name, stamp = row["name"], row["stamp"]
        check(stamp and second[row["cell"]] == stamp, "Independent OCR disagrees")
        keys = [k for k in windows if names[k] == original(name)]
        match = [(k, i) for k in keys for i in time_index[k].get(stamp, [])]
        evidence = dict(image_sha=sha256(name.encode()).hexdigest(), stamp=stamp,
                        partition=name.split("/")[0], matches=len(match), title_count=len(keys),
                        within_window=None, clip=None, index=None)
        if len(keys) == 1 and len(match) == 1:
            k, i = match[0]
            in_span = any(a <= i <= b for a, b in windows[k]["spans"])
            evidence.update(clip=k, index=i, within_window=in_span)
        bindings.append(evidence)
    return bindings


def classify(groups, names, by_title, evaluated):
    """Apply a collision to every member, including other hours and other viewpoints."""
    result = {}
    for group in groups:
        key = group["group"]
        check(key not in result and group["clips"])
        files = {f for k in group["clips"] for f in by_title.get(names[k], ())}
        train = sum(f.startswith("train_images/") for f in files)
        validation = sum(f.startswith("val_images/") for f in files)
        result[key] = dict(members=sorted(group["clips"]), public_train=train,
                           public_validation=validation, prior_validation=len(files & evaluated),
                           priority_cohort=bool(group["review_first"]), perimeter=group["perimeter"],
                           eligibility="hold" if files else "unknown", independent=None)
    return result


def audit(identity, public, plan, bank, archive, folder, output):
    groups, names, by_title, windows, _ = catalog(identity, public, plan)
    observations = prepare(identity, public, plan, bank, folder)
    evaluated = prior_validation(public)
    bindings = link(observations, readings(folder / "read.txt"), windows, names, times(windows, archive))
    result = classify(groups, names, by_title, evaluated)
    details = {}
    for key, window in windows.items():
        group = window["group"]
        check(key in result[group]["members"])
        hits = [v for v in bindings if v["clip"] == key]
        details[key] = dict(group=group, source=window["source"], **counts(hits))
    report = dict(families=result, clips=details, matches=bindings, validation=SCORED,
                  grouping=GROUPS, windows=PLAN, clocks=CLOCKS, inventory=NAMES, receipts=RECEIPTS,
                  allow_model_access=False, training=False, field_evidence=False, acceptance=False)
    return freeze(output, report)


def counts(hits):
    return dict(same_display=len(hits), within_window=sum(h["within_window"] is True for h in hits))


# Results from the closed, reproducible cohort. Custodians may rejoin them only
# after review export. No reviewer manifest, credential or answer is an input.
REPORTS = {
    "时标/overlap.json": EXPOSURE,
    "地形核对.json": "46b2a97161118612d1c3a53e74374dbb02f5a62511cc00569e5c454e9cf7b255",
    "过火范围.json": "0046a1cf0791576d62cb6efe12b6d82cae1553591178575ace2808cb11629b5e",
}
SUPPLEMENTAL = {
    "时标/overlap.json": EXPOSURE,
    "补录地形核对.json": "8778821f9decfea3c64dcbe563691301178cd59c6b3dbfad9703341ab5967cce",
    "过火范围.json": REPORTS["过火范围.json"],
    "补录计划.json": EXTRA_PLAN,
}


def combine(snapshot, exposure, relief, burned, supplement=None):
    from scripts.fire_projectx_review import FOLLOWUP, SUPPLEMENT
    extra = supplement is not None
    check(snapshot.get("views") == (SUPPLEMENT if extra else FOLLOWUP)
          and snapshot.get("allow_model_access") is False
          and snapshot["acceptance"] is snapshot["field_evidence"] is False
          and snapshot["independent_fires"] is None)
    check(all(doc["training"] is doc["field_evidence"] is doc["acceptance"] is False
              for doc in (exposure, relief, burned)))
    check(exposure["windows"] == PLAN)
    if extra:
        # New views have no title hits in the source catalogue. Per-image
        # matching has not been done for them. Preserve unknown rather than zero.
        check(supplement["exposure"] == EXPOSURE and supplement["allow_model_access"] is False)
        clips = {k: dict(source=v["source"], group=v["group"], same_display=None,
                        within_window=None) for k, v in supplement["clips"].items()}
        prior = {v["group"] for v in exposure["clips"].values()}
        check(not any(v["group"] in prior for v in clips.values()))
    else:
        clips = exposure["clips"]
    by_source = {item["source"]: key for key, item in clips.items()}
    keys = [case["source_sha256"] for case in snapshot["cases"]]
    check(len(set(keys)) == len(keys) == len(clips) and set(keys) == by_source.keys()
          and relief["plan"] == (EXTRA_PLAN if extra else PLAN)
          and relief["results"].keys() == clips.keys(), "Mismatched custody batch")
    output = []
    for case in snapshot["cases"]:
        key = by_source[case["source_sha256"]]
        hit = clips[key]
        group = hit["group"]
        family = exposure["families"][group]
        check(key in family["members"] and relief["results"][key]["group"] == group)
        check(not extra or family["eligibility"] == "unknown")
        # A title hit anywhere in the family affects the entire incident. No hit
        # is NOT evidence that an external checkpoint has not seen these images.
        evidence = dict(public_train=family["public_train"], prior_validation=family["prior_validation"],
                        public_validation=family["public_validation"], same_display=hit["same_display"],
                        within_window=hit["within_window"], eligibility=family["eligibility"],
                        training_history_verified=False, camera_link=None, onset=None,
                        terrain_hypothesis=relief["results"][key],
                        mapped_boundary=burned["groups"].get(group))
        output.append(dict(case, provenance=evidence))
    return dict(snapshot, cases=output, training=False,
                provenance_sources=SUPPLEMENTAL if extra else REPORTS)


def append_evidence(snapshot, folder):
    from scripts.fire_projectx_review import SUPPLEMENT
    private_folder(folder)
    private_folder(folder / "时标")
    reports = SUPPLEMENTAL if snapshot["views"] == SUPPLEMENT else REPORTS
    return combine(snapshot, *(load(folder / path, pin) for path, pin in reports.items()))


if __name__ == "__main__":
    import argparse
    import os
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "audit"))
    for field in ("identity", "public", "plan", "bank", "archive", "folder"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    inputs_ = args.identity, args.public, args.plan, args.bank
    if args.action == "prepare":
        print(len(prepare(*inputs_, args.folder, args.download)))
    else:
        check(not args.download)
        print(audit(*inputs_, args.archive, args.folder, args.folder / "overlap.json"))
