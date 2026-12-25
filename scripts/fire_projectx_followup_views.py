"""Bind the second camera cohort to anonymous review windows, never to incident truth."""
import argparse
from datetime import datetime
import json
from pathlib import Path

from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze, digest
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_followup import SELECTION, ORIGINALS, load
from scripts.fire_projectx_followup_clock import CLOCKS, sample_indices
from scripts.fire_projectx_hold_clock import parse, intervals
from scripts.fire_projectx_followup_ptz import POSES, summarize
from scripts.fire_projectx_views import CROP, RENDER, verify_spans, render

REGISTRY = "ca6f3faa760aac9a95058a5cd54bc2167e405cdb9706446fd01b5c8d0a71f1fe"
PLAN = "54fb550260512c16ef8fe4c02adeda054fcca09a73a04461fe1400492ca8de04"


def readings(path):
    """The second OCR process receives no reference digits. No majority votes."""
    result = {}
    for line in path.read_text().splitlines():
        name, text = json.loads(line)
        check(Path(name).name == name and name not in result)
        value = parse(text)
        check(value is not None, "Unreadable cross-check")
        result[name] = value
    return result


def verify_samples(key, record, clocks, samples):
    matched = set()
    rows = record["frames"]
    for i in sample_indices(len(rows)):
        expected = rows[i][2]
        if expected is None:
            continue
        name = f"{key}-{i}.png"
        check(samples.get(name) == expected, "Camera clock disagreement")
        read(clocks / name, record["checks"][name])
        matched.add(name)
    check(matched == set(record["checks"]) and matched)
    return matched


def eligible(row, details):
    # A nearby registration is a sampling anchor only. Never shift a
    # clock to fit it or turn a reference time into an onset label.
    pair = row["pair"]
    if row["flags"] or not pair:
        return []
    check(pair["days"] == 0 and pair["minute_delta"] == 0 and pair["same_name"]
          and 0 <= pair["distance_m"] <= 1000 and not pair["complex"]
          and pair["county_match"] and pair["source"] != "IA-IRWIN")
    when = datetime.fromisoformat(row["local"])
    check(when.utcoffset() is not None)
    wall = when.replace(tzinfo=None)
    chosen = []
    for window in details:
        start, end = (datetime.fromisoformat(window[x]) for x in ("first","last"))
        if start <= wall <= end and (end-start).total_seconds() >= 60:
            chosen.append([window["start"],window["end"]])
    check(len(chosen) <= 1, "Ambiguous registration time")
    return chosen


def select(originals, clocks, poses, stamps, matches):
    hold = load(originals / "selection.json", SELECTION)
    raw = load(originals / "originals.json", ORIGINALS)["records"]
    times = load(clocks / "index.json", CLOCKS)["records"]
    angles = load(poses / "index.json", POSES)["records"]
    check(raw.keys() == times.keys() == angles.keys() == hold["clips"].keys())
    source = load(matches, REGISTRY)
    rows = {r["group"]:r for r in source["records"]}
    check(not source["acceptance"] and len(rows) == len(source["records"]) == 49)
    samples = readings(stamps)
    matched = set()
    chosen = {}
    for k, group in hold["clips"].items():
        reg = rows[group]
        check(reg["irwin"] == hold["groups"][group]["event"])
        check(reg["uid"] == hold["groups"][group]["agency"])
        c = load(clocks / (k+".json"),times[k]["sha256"])
        p = load(poses / (k+".json"),angles[k]["sha256"])
        check(c["source"] == p["source"] == raw[k]["sha256"])
        check(c["group"] == p["group"] == raw[k]["group"] == group)
        check(p["clock_sha256"] == times[k]["sha256"] and p["selection"] == SELECTION)
        check(not any(p[flag] for flag in ("training","acceptance","field_evidence","blind_score")))
        check(not c["acceptance"] and c["utc_offset"] is None and p["utc_offset"] is None)
        check([t[:3] for t in c["frames"]] == [t[:3] for t in p["frames"]])
        matched.update(verify_samples(k,c,clocks,samples))
        check(intervals(c["frames"])["spans"] == times[k]["spans"])
        timing = summarize(c["frames"],[r[3] for r in p["frames"]])
        check(timing["minutes"] == p["minutes"] and timing["strict_spans"] == p["strict_spans"])
        spans = eligible(reg,timing["minutes"])
        if spans:
            verify_spans(p["frames"],spans)
            chosen[k] = dict(group=group, source=p["source"], spans=spans, clock=times[k]["sha256"],
                             telemetry=angles[k]["sha256"])
    check(matched == samples.keys() and len(matched) == 533)
    check(len(chosen) == len({r["group"] for r in chosen.values()}) == 9)
    return dict(archive=ORIGINALS, selection=SELECTION, ptz=POSES, clocks=CLOCKS, registry=REGISTRY,
                cross_check=digest(samples), clips=chosen, acceptance=False, allow_model_access=False,
                field_evidence=False, training=False, verified_onsets=0)


def prepare(originals, clocks, poses, stamps, matches, out):
    for directory in (originals,clocks,poses,out):
        private_folder(directory)
    plan = select(originals,clocks,poses,stamps,matches)
    # Commit every eligible clip before any scene pixels are decoded.
    check(digest(plan) == PLAN)
    pin = freeze(out / "plan.json",plan)
    clips = {}
    for key, info in plan["clips"].items():
        p = load(poses / (key+".json"),info["telemetry"])
        rows = p["frames"]
        used = verify_spans(rows,info["spans"])
        folder = out / key
        folder.mkdir(mode=0o700,exist_ok=True)
        private_folder(folder)
        receipt = folder / "receipt.json"
        check(not receipt.is_symlink())
        raw = read(originals / (key+".mp4"),info["source"])
        if receipt.exists():
            prior = json.loads(receipt.read_bytes())
            check(prior["plan"] == pin and prior["source"] == info["source"])
            hashes = prior["hashes"]
            check(set(hashes) == set(map(str,used)))
            for i in used:
                read(folder / f"{i}.jpg", hashes[str(i)])
        else:
            hashes = render(raw,rows,used,folder)
            freeze(receipt,dict(plan=pin,source=info["source"],hashes=hashes))
        clips[key] = dict(**info,frames=rows,jpeg=hashes)
        print("verified",len(clips),len(hashes),flush=True)
    data = dict(archive=ORIGINALS,ptz=POSES,plan=pin,crop=CROP,render=RENDER,clips=clips,
                acceptance=False, allow_model_access=False, field_evidence=False, training=False)
    from scripts.fire_projectx_review import FOLLOWUP
    check(digest(data) == FOLLOWUP, "Review frames or telemetry changed")
    print("review",freeze(out / "views.json",data),flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("originals","clocks","poses","stamps","matches","out"):
        parser.add_argument(field,type=Path)
    prepare(**vars(parser.parse_args()))
