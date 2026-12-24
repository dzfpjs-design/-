"""Private, post-adjudication cross-file attribution. No predictions, release or training."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import os
from pathlib import Path

from scripts import fire_incident_units as units, fire_registry_overlap as registry
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_blind_store import _overlap
from scripts.fire_boundary_archive import OFFLINE

# The independently pinned 177-registration inventory, before adding review coverage.
INVENTORY = "23d6cf227570fcc8b02034a54bc8d92af69ef6c5a62f02cd01184d7cb7f87de0"


def worksheet(inventory, closed, receipt):
    data = units.locked(inventory, INVENTORY)
    registry.after_review(data, closed, receipt)
    # Re-read only the exact verified export. No database, scores, reviewer notes or roles in output.
    export = units.locked(closed, receipt)
    windows, by_clip, marks = {}, defaultdict(list), {}
    for row in data["views"]:
        if row["kind"] != "boundary":
            continue
        uid = row["uid"]
        check(not row["cross_group"], "Registry dependencies require reconciliation")
        windows[uid] = dict(dispatch=data["catalog"][uid]["number"], camera=row["camera"],
                            clip=row["clip"], start=row["epochs"][0], end=row["epochs"][-1],
                            coverage={k:row["coverage"][k] for k in ("both","total","first_gap")})
        by_clip[row["clip"]].append(row)
    for case in export["cases"]:
        units.intervals._sequence(case)  # Recompute the decision, original clock and follow-up boxes.
        clip = case["source_sha256"]
        rows = by_clip.pop(clip)
        for row in rows:
            windows[row["uid"]]["clip_verdict"] = case["answer"]["verdict"]
        if case["answer"]["verdict"] != "smoke":
            check(case["first_minute"] == [] and all(case[k] is None for k in
                  ("first_visible_epoch", "last_clear_epoch", "gap_seconds")), "Unexpected smoke marks")
            continue
        # Rebuild from the final answer, never from the union of the two reviewers' proposals.
        answer = case["answer"]
        for idx, boxes in [(answer["first"], answer["boxes"])] + [
                (mark["frame"], mark["boxes"]) for mark in answer.get("followup", [])]:
            epoch = case["start_epoch"] + case["times"][idx]
            candidates = sorted(v["uid"] for v in rows if epoch in v["epochs"])
            check(candidates, "Exposure outside the registration clock")
            for box in boxes:
                # Canonicalize integers and signed zero so duplicate geometry cannot become two marks.
                geometry = [float(x) if x else 0.0 for x in box]
                key = digest([clip, epoch, geometry])
                if key in marks:
                    check(marks[key]["box"] == geometry and marks[key]["epoch"] == epoch
                          and marks[key]["clip"] == clip and marks[key]["candidates"] == candidates,
                          "Inconsistent mark identity")
                    marks[key]["duplicates"] += 1
                else:
                    marks[key] = dict(clip=clip, epoch=epoch, box=geometry,
                                      candidates=candidates, duplicates=0)
    check(not by_clip and windows, "Missing registration window")
    return dict(inventory=INVENTORY, closed=receipt, windows=windows, marks=marks,
                new_eligible=0, **OFFLINE)


def reconcile(sheet, signed):
    """Bind one declaration per final box. No inference of identity from geometry or timing."""
    units.fields(signed, "worksheet links")
    check(signed["worksheet"] == digest(sheet), "Different adjudication worksheet")
    marks, windows, choices = sheet["marks"], sheet["windows"], signed["links"]
    check(isinstance(choices, dict) and choices.keys() == marks.keys(), "Every box needs a disposition")
    claims, tracks, by_clip = defaultdict(list), defaultdict(list), defaultdict(list)
    pending, conflicts = [], defaultdict(set)
    for key, mark in marks.items():
        decision = choices[key]
        if decision is None:
            pending.append(key)
            continue
        units.fields(decision, "irwin dispatch plume evidence_sha256")
        uid = units.canonical(decision["irwin"])
        check(uid == decision["irwin"] and uid in mark["candidates"] and
              decision["dispatch"] == windows[uid]["dispatch"], "Wrong registration or clock")
        units.pin(decision["evidence_sha256"])
        tracks[units.pin(decision["plume"])].append(key)
        by_clip[mark["clip"]].append(key)
        claims[uid].append(key)

    for keys in tracks.values():
        owners = {choices[k]["irwin"] for k in keys}
        if len(owners) > 1:
            for uid in owners:
                conflicts[uid].add("competing_registration")
    for keys in by_clip.values():
        # Never use overlapping boxes as proof of identity. Quarantine both claims even if
        # the submitted track identifiers differ. All marks belong to one first-minute window.
        for a, b in combinations(keys, 2):
            left, right = choices[a]["irwin"], choices[b]["irwin"]
            if left != right and _overlap(marks[a]["box"], marks[b]["box"]):
                conflicts[left].add("overlapping_claim")
                conflicts[right].add("overlapping_claim")

    registrations = {}
    for uid in sorted(windows):
        keys = sorted(claims.get(uid, []), key=lambda key: (marks[key]["epoch"], key))
        status = "conflict" if uid in conflicts else "declared" if keys else "unassigned"
        # One entry per IRWIN even with several observations or plumes. Do not transfer
        # a whole clip's first-visible or last-clear time to any of its registrations.
        registrations[uid] = dict(status=status, reasons=sorted(conflicts.get(uid, ())),
                                  coverage=windows[uid]["coverage"],
                                  clip_verdict=windows[uid]["clip_verdict"],
                                  pending=[k for k in sorted(pending) if uid in marks[k]["candidates"]],
                                  marks=keys, observed_epochs=sorted({marks[k]["epoch"] for k in keys})
                                  if status == "declared" else [])
    return dict(worksheet=signed["worksheet"], declarations=digest(signed),
                registrations=registrations, pending=sorted(pending), evidence_verified=False,
                references={key:dict(plume=v["plume"], evidence_sha256=v["evidence_sha256"])
                            for key,v in choices.items() if v is not None},
                summary=dict(Counter(v["status"] for v in registrations.values())),
                new_eligible=0, **OFFLINE)


def run(inventory, closed, receipt, output, links=None, links_sha=None):
    check((links is None) == (links_sha is None), "Supply declarations and their digest together")
    check(output.resolve() == output.absolute(), "Use a direct private output directory")
    for path in [inventory, closed] + ([] if links is None else [links]):
        check(path.absolute() == path.resolve() and not output.absolute().is_relative_to(path.absolute().parent)
              and not path.absolute().is_relative_to(output.absolute()), "Keep custody folders separate")
        private_folder(path.parent)
        check(path.is_file() and path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077,
              "Require private custody files")
    sheet = worksheet(inventory, closed, receipt)
    if links is None:
        name, result = "worksheet.json", sheet
    else:
        name, result = "associations.json", reconcile(sheet, units.locked(links, links_sha))
    output.mkdir(mode=0o700, exist_ok=True)
    private_folder(output)
    check(all(file.name == name for file in output.iterdir()), "Use a dedicated output directory")
    return freeze(output / name, result)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("closed", type=Path)
    parser.add_argument("receipt")
    parser.add_argument("output", type=Path)
    parser.add_argument("--links", type=Path)
    parser.add_argument("--links-sha")
    args = parser.parse_args()
    print(run(args.inventory, args.closed, args.receipt, args.output, args.links, args.links_sha))


if __name__ == "__main__":
    main()
