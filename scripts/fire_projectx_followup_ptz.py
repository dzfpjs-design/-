"""Read printed PTZ only, never scene content. Times and angles are uncalibrated.

python -m scripts.fire_projectx_followup_ptz ROOT CLOCKS SEALED REFERENCES PTZ OUT [--partial]
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re

from scripts import fire_projectx_ptz as ptz
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_followup import LIMIT, SELECTION, load
from scripts.fire_projectx_followup_clock import CLOCKS, band, strips
from scripts.fire_projectx_hold_clock import STYLES, inputs, intervals

POSES = "f426899865cf660b42daa8ebaf0eceef2e3126dfd174579fa0db3a3afd3755b1"
MAX_STEP_MS = 5000
STYLES_13 = {STYLES[tag] for tag in ptz.SOURCES}
BANKS = {}


def read_json(path):
    check(not path.is_symlink() and path.is_file())
    raw = path.read_bytes()
    item = json.loads(raw)
    check(sha256(raw).hexdigest() == digest(item))
    return item


def build_banks(sealed, references, expected):
    """Only the known coordinate and clock cells of the three original devices."""
    clips, keys, source = inputs(sealed)
    prior = ptz.read(expected, ptz.PTZ)["clips"]
    sets = {}
    for tag, (name, x, _) in ptz.SOURCES.items():
        key = keys[tag]
        item = prior[key]
        ref = ptz.read(references / (key+".json"), item["clock_sha256"])
        check(ref["source"] == clips[key]["sha256"] == item["source"])
        dates = dict(ptz.DATES[name])
        targets = set(dates) | {0} | ({47, 71} if name == "Holy" else set())
        coords, times = {}, {}
        for i, (pts, pixels) in enumerate(strips(source(tag), False)):
            if i in targets:
                frame = ref["frames"][i]
                check(frame[:2] == [i, pts])
                strip = band(pixels, STYLES[tag])
                coords[i] = ptz.cells(strip[:, x:x+13*25]).copy()
                if i in dates:
                    left = frame[3]
                    times[i] = ptz.cells(strip[:, left:left+13*22]).copy()
            if i == max(targets):
                break
        check(set(coords) == targets)
        sets[tag] = coords, times
    banks = {STYLES[tag]: ptz.references(sets, tag) for tag in ptz.SOURCES}
    for tag in ptz.SOURCES:
        key = keys[tag]
        item = prior[key]
        ref = ptz.read(references / (key+".json"), item["clock_sha256"])
        poses = scan(source(tag), False, STYLES[tag], ref["frames"], banks[STYLES[tag]])
        report = summarize(ref["frames"], poses)
        check(digest(report["frames"]) == digest(item["frames"]), "Reference PTZ read changed")
        check(report["spans"] == item["spans"])
    return banks


def locate(strip, phase, bank):
    """Find one X: prefix on the device glyph grid. Never choose among competing overlays."""
    import numpy as np

    check(strip.shape[0] == 16 and 0 <= phase < 13)
    count = (strip.shape[1]-phase)//13
    if count < 25:
        return None
    cells = ptz.cells(strip[:, phase:phase+13*count])
    candidates = np.arange(count-24)
    for j, token in enumerate("X:"):
        for cut in ptz.THRESHOLDS:
            refs = np.stack([a for label, a in bank if label == token]) > cut
            bits = cells[candidates+j] > cut
            dist = np.count_nonzero(bits[:, None] != refs[None], axis=2).min(axis=1)
            candidates = candidates[dist <= ptz.MAX_MISMATCH]
            if not len(candidates):
                return None
    if len(candidates) == 1:
        start = candidates[0]
        return cells[start:start+25].copy()
    return None


def scan(raw, mkv, style, clock, bank):
    import numpy as np

    phases = {x % 13 for _, _, _, x in clock if x is not None}
    check(len(phases) == 1, "Unstable grid")
    phase, = phases
    poses, pending = [], []

    def flush():
        if pending:
            matrix = np.stack([v for _, v in pending])
            a, b = [ptz.decode(matrix, bank, cut) for cut in ptz.THRESHOLDS]
            for (i,_), text, other in zip(pending,a,b,strict=True):
                if text.split(" ",3)[:3] == other.split(" ",3)[:3]:
                    poses[i] = ptz.parse(text)
            pending.clear()

    for i, (pts, pixels) in enumerate(strips(raw, mkv)):
        check(i < len(clock) and clock[i][:2] == [i, pts], "Frame order changed")
        data = locate(band(pixels, style), phase, bank)
        poses.append(None)
        if data is not None:
            pending.append((i,data))
        if len(pending) == 96:
            flush()
    flush()
    check(len(poses) == len(clock))
    return poses


def summarize(clock, poses):
    check(len(clock) == len(poses) > 0)
    safe = intervals(clock)["spans"]
    spans = ptz.segments(poses,safe)
    strict = []
    for left, right in spans:
        start = left
        for i in range(left+1, right+2):
            if i > right or ptz.delta(clock[i-1][2], clock[i][2]) > MAX_STEP_MS:
                if i-start >= 2:
                    strict.append([start,i-1])
                start = i
    details = []
    for start, end in strict:
        duration = ptz.delta(clock[start][2],clock[end][2])
        if duration >= 60000:
            details.append(dict(start=start,end=end,ptz=poses[start],duration_ms=duration,
                                first=clock[start][2],last=clock[end][2]))
    return dict(frames=[[*t[:3],v] for t,v in zip(clock,poses,strict=True)],
                spans=spans, strict_spans=strict, minutes=details,
                summary=dict(frames=len(poses),recognized=len(poses)-poses.count(None),
                             changed=sum(bool(a and b and a!=b) for a,b in zip(poses,poses[1:])),
                             at_least_minute=len(details)))


def prepare(banks):
    BANKS.update(banks)


def measure(job):
    root, clocks, out, key, group = job
    meta = read_json(root / (key+".json"))
    clock = read_json(clocks / (key+".json"))
    check(meta["group"] == clock["group"] == group and clock["source"] == meta["sha256"])
    check(clock["acceptance"] is False and clock["utc_offset"] is None)
    paths = [root / (key+ext) for ext in (".mp4",".mkv")]
    check(not any(p.is_symlink() for p in paths))
    src, = [p for p in paths if p.is_file()]
    check(0 < src.stat().st_size == meta["size"] <= LIMIT)
    raw = src.read_bytes()
    check(sha256(raw).hexdigest() == meta["sha256"])
    frames = clock["frames"]
    style = tuple(clock["style"] or ())
    supported = style in STYLES_13 and len({r[3] % 13 for r in frames if r[3] is not None}) == 1
    identity = dict(group=group,source=meta["sha256"],selection=SELECTION,
                    clock_sha256=digest(clock),references=ptz.PTZ, max_step_ms=MAX_STEP_MS,
                    style=clock["style"],supported=supported,utc_offset=None,
                    field_evidence=False,acceptance=False,training=False,blind_score=False,
                    geographic_bearing=None)
    target = out / (key+".json")
    receipt = out / (key+".sha256")
    check(not target.is_symlink() and not receipt.is_symlink())
    if target.exists() and receipt.exists():
        saved = ptz.read(target,read_json(receipt)["sha256"])
        check(all(saved[k] == v for k,v in identity.items()),"Input changed")
        poses = [r[3] for r in saved["frames"]]
    elif supported:
        poses = scan(raw, src.suffix==".mkv", style, frames, BANKS[style])
    else:
        poses = [None]*len(frames)
    detail = summarize(frames,poses)
    pin = freeze(target,dict(**identity,**detail))
    freeze(receipt,dict(sha256=pin))
    return key, dict(sha256=pin, supported=supported, **detail["summary"])


def run(root, clocks, sealed, references, expected, out, partial=False, workers=2, limit=None):
    check(1 <= workers <= 4 and (limit is None or partial and limit > 0))
    out.mkdir(mode=0o700,exist_ok=True)
    for folder in (root,clocks,sealed,references,out):
        private_folder(folder)
    plan = load(root / "selection.json",SELECTION)
    check(not any(plan[k] for k in ("acceptance","training","field_evidence","blind_score")))
    jobs = []
    for key, group in sorted(plan["clips"].items()):
        check(re.fullmatch(r"[0-9a-f]{64}",key))
        path = clocks / (key+".json")
        if partial and not path.exists():
            continue
        jobs.append((root,clocks,out,key,group))
    check(jobs)
    if not partial:
        index = load(clocks / "index.json", CLOCKS)
        check(index["selection"]==SELECTION and index["records"].keys()==plan["clips"].keys())
        for _,_,_,key,_ in jobs:
            ptz.read(clocks / (key+".json"),index["records"][key]["sha256"])
    banks = build_banks(sealed,references,expected)
    print("PTZ reference tracks reproduced", len(ptz.SOURCES), flush=True)
    records = {}
    with ProcessPoolExecutor(max_workers=workers,initializer=prepare,initargs=(banks,)) as pool:
        for key, result in pool.map(measure,jobs[:limit]):
            records[key] = result
            print("PTZ",key[:12],result["recognized"],result["at_least_minute"],flush=True)
    totals = {k:sum(r[k] for r in records.values()) for k in
              ("supported","frames","recognized","changed","at_least_minute")}
    totals.update(clips=len(records),minute_clips=sum(bool(r["at_least_minute"]) for r in records.values()))
    if not partial:
        manifest = dict(selection=SELECTION,references=ptz.PTZ,records=records,
                        summary=totals,acceptance=False,field_evidence=False,training=False,blind_score=False)
        check(digest(manifest) == POSES, "Changed device telemetry")
        freeze(out / "index.json", manifest)
    print(totals,flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root","clocks","sealed","references","expected","out"):
        parser.add_argument(arg,type=Path)
    parser.add_argument("--partial",action="store_true")
    parser.add_argument("--workers",type=int,default=2)
    parser.add_argument("--limit",type=int)
    run(**vars(parser.parse_args()))
