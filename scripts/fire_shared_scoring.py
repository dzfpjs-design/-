"""Post-adjudication, per-registration localization on an already released boundary comparison.

No model, key, footage or reviewer service is opened. A declared box is not an ignition clock.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import os
from pathlib import Path

from scripts import fire_blind_compare as compare, fire_incident_units as units
from scripts import fire_opened_crosscheck as opened, fire_shared_incidents as shared
from scripts.fire_blind_infer import ARMS, cached, check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_boundary_archive import OFFLINE

# Existing boundary release only. An independent custodian also pins the whole comparison.
RECEIPT = "ea1c00158da9729a95fad2605157e5158729842fb7fe4b011ca2cd1cd471d781"
PLAN = "98b918bf45d86d5f375f2747d0b238e1eb33e8b2c0bef48d1560045fc59b818a"


def check_release(recipe, comparison):
    """Check a locked release without loading model runtimes or key material."""
    # The original inference source digests refer to the frozen worker, which
    # may differ from this scorer. Their provenance depends on the external lock.
    units.fields(recipe, "arms weights thresholds sources versions provider")
    units.fields(recipe["versions"], "cv2 numpy ort pillow av libav")
    sources = recipe["sources"]
    check(recipe["arms"] == list(ARMS) and recipe["weights"] == units.WEIGHTS
          and recipe["thresholds"] == [.9, .5] and recipe["provider"] == "cpu"
          and all(recipe["versions"].values()) and isinstance(sources, dict) and sources
          and all(name and units.pin(value) for name, value in sources.items()),
          "Different comparison recipe")
    # Match exactly the three files hashed by fire_blind_release.release.
    files = (Path(compare.__file__), Path(units.intervals.__file__),
             Path(__file__).with_name("fire_blind_release.py"))
    check(comparison.get("scorer") == {p.name: sha256(p.read_bytes()).hexdigest() for p in files},
          "Use the scoring source versions from the release")


def restrictions(inventory, cases, packets, usage, known):
    """Carry known source, image, identity and camera-day collisions through linked groups."""
    reasons, keys = defaultdict(set), defaultdict(set)
    groups = {}
    units.blockers(usage, [], known)  # Validate usage fields before expanding metadata.
    days = set(known[2])
    for records in [*usage["weights"].values(),usage["development"],usage["calibration"]]:
        days.update(units.exposure(v) for v in records)
    for view in inventory["views"]:
        block, clip = view["block"], view["clip"]
        if view["kind"] == "boundary":
            groups[view["uid"]] = block
        ids = {view["uid"], *view.get("other", []), *view.get("unplaced", [])}
        ids.update(r["uid"] for r in view.get("rivals", []) if r["possible"] or r["original"])
        camera = units.camera(view["camera"])
        keys[block].update(("incident", uid) for uid in ids)
        exposure = {(camera,units.utc_day(t)) for t in view["epochs"]}
        keys[block].update(("day",*d) for d in exposure)
        if not exposure.isdisjoint(days):
            reasons[block].add("camera_day_overlap")
        if view["cross_group"]:
            reasons[block].add("cross_group")
        keys[block].add(("clip",clip))
        # Other views supply only dependency metadata, never frame hashes or scores.
        rows = packets.get(clip,[])
        keys[block].update(("image",r["sha256"]) for r in rows)
        case = cases.get(clip,dict(source_sha256=clip,group=None))
        records = [dict(irwin=uid,case=case,camera=camera,rows=rows) for uid in ids]
        reasons[block].update(units.blockers(usage,records,known))
    excluded = opened.propagate(keys,{k for k,v in reasons.items() if v})
    return {uid:sorted(reasons[k] or {"associated_group"}) if k in excluded else []
            for uid,k in groups.items()}


def score(sheet, associations, review, packets, blocked):
    """Each prediction can credit at most one owner. Never reuse clip-level timing."""
    marks, windows = sheet["marks"], sheet["windows"]
    entries = associations["registrations"]
    check(entries.keys() == windows.keys() == blocked.keys())
    cases = {c["source_sha256"]:c for c in review["cases"]}
    check(cases.keys() == packets.keys() == {v["clip"] for v in windows.values()})
    both, by_time = {}, {}
    for clip, case in cases.items():
        seen = [set(case["reviews"][role]["answer"]["seen"]) for role in ("a","b")]
        times = [t+case["start_epoch"] for t in case["times"]]
        check([r["epoch"] for r in packets[clip]] == times, "Wrong exposure clock")
        both[clip] = {times[i] for i in seen[0] & seen[1]}
        by_time[clip] = dict(zip(times,packets[clip],strict=True))

    # A single predicted rectangle can overlap two distinct, mutually disjoint labels
    # at exactly 0.5 IoU. Include even unresolved and excluded boxes in this veto.
    owners = {k:uid for uid,row in entries.items() for k in row["marks"]}
    hits, ambiguous = defaultdict(set), defaultdict(set)
    for key, mark in marks.items():
        clip, t = mark["clip"],mark["epoch"]
        for arm in ARMS:
            result = compare.match(by_time[clip][t][arm],[mark["box"]])
            if result and result[-1]:
                hits[clip,t,arm].add(owners.get(key))
    for key, ids in hits.items():
        if len(ids)>1:
            for uid in ids:
                ambiguous[uid].add(key)

    rows = {}
    for uid, item in entries.items():
        clip = windows[uid]["clip"]
        reasons = set(blocked[uid])
        if item["status"] != "declared":
            reasons.add(item["status"])
        if item["pending"]:
            reasons.add("unresolved_box")
        times = item["observed_epochs"]
        if not set(times) <= both[clip]:
            reasons.add("unreviewed_exposure")
        if ambiguous[uid]:
            reasons.add("ambiguous_prediction")
        row = dict(reasons=sorted(reasons),coverage=item["coverage"],verdict=item["clip_verdict"])
        rows[uid] = row
        if reasons or not times:
            continue
        origin = times[0]
        selected = [t for t in times if 0 <= t-origin <= 60]
        row.update(first_declared=origin,declared_exposures=len(selected))
        for name, common in (("each",False),("common",True)):
            row[name] = {}
            for arm in ARMS:
                valid = [t for t in selected if all(by_time[clip][t][a] is not None
                                                   for a in (ARMS if common else (arm,)))]
                first = next((t for t in valid if hits[clip,t,arm] == {uid}),None)
                row[name][arm] = dict(status="matched" if first is not None else
                                      "not_matched_on_marks" if valid else "unavailable",
                                      evaluated=len(valid),
                                      after_declaration=first-origin if first is not None else None)

    summary = {name:{arm:dict(Counter(r[name][arm]["status"] for r in rows.values() if name in r))
                     for arm in ARMS} for name in ("each","common")}
    return dict(registrations=rows,summary=summary,excluded=sum(bool(r["reasons"]) for r in rows.values()),
                mode="declared_boxes_only",new_eligible=0,evidence_verified=False,**OFFLINE)


def run(root, folder, inputs, lock_sha, output):
    """Read a pinned, closed comparison plus a separate, privately held attribution package."""
    for directory in (folder,inputs,output):
        check(directory.absolute()==directory.resolve(),"Use direct paths")
    for a,b in ((folder,inputs),(inputs,output),(output,folder)):
        check(not a.resolve().is_relative_to(b.resolve()) and not b.resolve().is_relative_to(a.resolve()),
              "Keep evidence and results separate")
    for directory in (folder,inputs):
        private_folder(directory)
    lock = units.locked(inputs/"scoring-lock.json",lock_sha)
    units.fields(lock,"export plan comparison commitment links associations usage")
    def load(directory,name):
        return units.locked(directory/(name+".json"),lock[name])

    inventory = inputs/"registry.json"
    sheet = shared.worksheet(inventory,folder/"export.json",lock["export"])
    review = load(folder,"export")
    associations = shared.reconcile(sheet,load(inputs,"links"))
    check(digest(associations)==digest(load(inputs,"associations")),"Attribution changed")
    commitment = load(folder,"commitment")
    units.fields(commitment, "index run reviews")
    check(commitment["index"]==RECEIPT and commitment["reviews"]==digest(review),"Wrong release")
    check(commitment["run"]==PLAN,"Unexpected frozen plan")
    plan = load(folder,"plan")
    comparison = load(folder,"comparison")
    check_release(plan["recipe"], comparison)
    check(comparison["commitment"]==RECEIPT and comparison["mode"]=="reviewed"
          and digest(units.intervals._checked_score(folder,review))==digest(comparison),
          "Changed comparison")
    cases, packets = {}, {}
    for case in review["cases"]:
        clip = case["source_sha256"]
        seq = units.intervals._sequence(case)
        check(clip not in cases)
        cases[clip] = case
        packets[clip] = cached(folder,seq,digest(plan))
    index = units.locked(folder/"index.json",comparison["index"])
    check(index==dict(run=digest(plan),views={cases[k]["id"]:digest(v) for k,v in packets.items()}),
          "Packet changed during scoring")
    blocked = restrictions(units.locked(inventory,shared.INVENTORY),cases,packets,
                           load(inputs,"usage"),opened.opened(root))
    result = score(sheet,associations,review,packets,blocked)
    output.mkdir(mode=0o700,exist_ok=True)
    private_folder(output)
    check(all(f.name=="diagnostic.json" for f in output.iterdir()),"Dedicated output required")
    return freeze(output/"diagnostic.json",dict(result,lock=lock_sha,inventory=shared.INVENTORY))


if __name__=="__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root","folder","inputs","output"):
        parser.add_argument(name,type=Path)
    parser.add_argument("--lock-sha",required=True)
    print(run(**vars(parser.parse_args())))
