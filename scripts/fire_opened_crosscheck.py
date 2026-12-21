"""Add known opened-camera exposures to the legacy incident exclusions. Offline only."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path

from scripts import fire_incident_units as units
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_cite_archive import member
from scripts.fire_cite_score import CLOCK, FRAMES

# joins.json was bound by fire_tas_review.CAMERAS. Use the identity-only file,
# never the alarms/boxes from camera.json or any raw footage.
JOINS = "f2d1bb8cf0a1d05fce0b8753752cae246fe719d70250a60d5a99990ac7d815af"
PINS = dict(origin=units.ORIGIN, joins=JOINS, clock=CLOCK, frames=FRAMES)
KEYS = ("incident_ids", "frame_hashes", "camera_days")


def _file(root, relative, pin):
    path = root / relative
    check(path.resolve() == path.absolute(), "Linked source path")
    return units.locked(path, pin)


def _cite(clocks, images, joins):
    """Use every opened sequence for exposure checks, even without an incident link."""
    check(joins["acceptance"] is False and joins["field_evidence"] is False)
    ids = {units.canonical(k) for k in joins["registries"]}
    check(len(ids) == len(joins["registries"]), "Duplicate incident alias")
    clocks_by_id = {member(r["split"] + "/" + r["name"]): r for r in clocks}
    check(len(clocks_by_id) == len(clocks) and clocks_by_id.keys() == images.keys(),
          "Exposure inventory mismatch")
    by_time, by_hash = defaultdict(set), defaultdict(set)
    linked, days = {}, set()
    total = 0
    for key, r in clocks_by_id.items():
        station, name = units.camera(r["camera"]), r["name"]
        if name in joins["views"]:
            check(r["split"] in ("train", "val") and name not in linked,
                  "Unexpected incident link")
            linked[name] = units.canonical(joins["views"][name]["id"])
        pics = images[key]
        times = [f["epoch"] for f in r["frames"]]
        check(times and all(type(t) is int and units.valid_seconds(t) for t in times)
              and all(x < y for x, y in zip(times, times[1:]))
              and pics["time"] == [t-times[0] for t in times], "Exposure clock mismatch")
        for frame, pic, src in zip(r["frames"], pics["frames"], pics["source"], strict=True):
            check(src == "pyronear2025/data/" + frame["frame"]
                  and pic["file"] == sha256(src.encode()).hexdigest() + ".jpg",
                  "Frame identity mismatch")
            epoch, sha = frame["epoch"], units.pin(pic["sha256"])
            by_time[station, epoch].add(sha)
            by_hash[sha].add((station, epoch))
            days.add((station, units.utc_day(epoch)))
            total += 1
    check(linked.keys() == joins["views"].keys() and set(linked.values()) == ids,
          "Incomplete incident mapping")
    stats = dict(sequences=len(clocks), linked_sequences=len(linked), exposures=total,
                 camera_seconds=len(by_time),
                 seconds_with_multiple_hashes=sum(len(v) > 1 for v in by_time.values()),
                 hashes_with_multiple_camera_seconds=sum(len(v) > 1 for v in by_hash.values()))
    return (ids, set(by_hash), days), stats


def _size(index):
    return dict(zip(KEYS, map(len, index), strict=True))


def build(root):
    original = units.opened(root)
    source = root / "首烟与连续值守实测-0130/人工核验"
    incoming, stats = _cite(
        _file(source, "绝对时钟/clock.json", CLOCK)["records"],
        _file(source, "frames.json", FRAMES)["entries"],
        _file(root, "火场反查与同刻前序-0204/joins.json", JOINS),
    )
    both = list(zip(original, incoming, strict=True))
    merged = tuple(a | b for a, b in both)
    summary = dict(
        mode="opened_crosscheck", inputs=PINS, before=_size(original), cite=_size(incoming),
        shared=_size([a & b for a, b in both]), added=_size([b - a for a, b in both]),
        after=_size(merged), inventory=stats,
        exclusions_sha256=digest([sorted(s) for s in merged]),
        independent_fires=None, new_eligible=0, acceptance=False, field_evidence=False,
    )
    return merged, summary


def opened(root):
    """Compatible with the known-exposure argument to fire_incident_units.join."""
    return build(root)[0]


def propagate(keys, touched):
    """Follow archive blocks, possible fire identities and camera days to closure."""
    owners = {}
    for source, values in keys.items():
        for key in values:
            owners.setdefault(key,set()).add(source)
    pending = list(touched)
    excluded = set(touched)
    while pending:
        for key in keys[pending.pop()]:
            related = owners.pop(key,set()) - excluded
            excluded.update(related)
            pending.extend(related)
    return excluded


def dependencies(root, cases, usage, known, packets, links):
    # Keep the signed 41 original group identities and reviewer work intact.
    # Only impose additional exclusions. Never score an extra camera as an event.
    from scripts.fire_second_angles import dependency_index
    parents, extras = dependency_index(root)
    raw = {c["source_sha256"]:c for c in cases}
    check(len(raw)==len(cases) and raw.keys()==parents.keys(), "Different review cohort")
    check({c["id"] for c in cases}==links.keys()==packets.keys(), "Missing verified links")
    original, inverse = {}, {}
    keys = {}
    ids, frames, days = map(set,known)
    files, groups, touched = set(), set(), set()
    for bucket in [*usage["weights"].values(),usage["development"],usage["calibration"]]:
        for row in bucket:
            files.add(row["source_sha256"])
            groups.add(row["group"])
            days.add(units.exposure(row))
            frames.add(row["frame_sha256"])
            if row["irwin"] is not None:
                ids.add(units.canonical(row["irwin"]))
    for source,meta in parents.items():
        c = raw[source]
        old,alias = meta["old"],c["group"]
        check(original.setdefault(old,alias)==alias and inverse.setdefault(alias,old)==old,
              "Archive blocks changed")
        link = links[c["id"]]
        check(link["source_sha256"]==source, "Reassigned review media")
        possible = {meta["identity"], *meta["others"]}
        if link["irwin"] is not None:
            possible.add(units.canonical(link["irwin"]))
        rows = packets[c["id"]]
        cameras = {meta["station"],units.camera(link["camera"])}
        observed = {(camera,units.utc_day(r["epoch"])) for camera in cameras for r in rows}
        keys[source] = {("block",meta["block"])}
        keys[source].update(("fire",uid) for uid in possible)
        keys[source].update(("day",v) for v in observed)
        # An unlocated report may disqualify this sample on a usage hit.
        # It does not prove that all cameras operating that day saw the same fire.
        if (source in files or alias in groups or not ids.isdisjoint(possible)
                or not ids.isdisjoint(meta["unplaced"]) or not days.isdisjoint(observed)
                or any(r["sha256"] in frames for r in rows)):
            touched.add(source)
    for parent,sha,exposures in extras:
        keys[parent].update(("day",v) for v in exposures)
        if sha in files or not days.isdisjoint(exposures):
            touched.add(parent)
    return propagate(keys,touched)


def reviewed(root, folder, lock_sha):
    # Keep the legacy decision as a reference. It must pass all of the original
    # double-review, permissions, registry, model and plan checks before use.
    known, summary = build(root)
    before = units.reviewed(root, folder, lock_sha)
    lock = _file(folder, "incident-lock.json", lock_sha)
    units.fields(lock, "export comparison plan usage links")
    data = {k: _file(folder, k+".json", pin) for k, pin in lock.items()}
    plan = digest(data["plan"])
    # The previous comparison seals the canonical JSON object, not the spacing
    # of its serialization. Keep that convention for reformatted older indices.
    path = folder / "index.json"
    check(path.is_file() and path.resolve() == path.absolute(), "Invalid comparison index")
    index = json.loads(path.read_bytes(), object_pairs_hook=units.unique)
    check(digest(index) == data["comparison"]["index"], "Changed comparison index")
    cases = data["export"]["cases"]
    check(index["run"] == plan and index["views"].keys() == {c["id"] for c in cases})
    packets = {}
    for case in cases:
        key = case["id"]
        rows = units.intervals.cached(folder, units.intervals._sequence(case), plan)
        check(rows and digest(rows) == index["views"][key], "Changed review packet")
        packets[key] = rows
    excluded = dependencies(root,cases,data["usage"],known,packets,data["links"])
    after = units.join(data["export"], data["comparison"], data["links"], packets,
                       units.registry(root), data["usage"], known, quarantined_sources=excluded,
                       captures=units.capture_index(root))
    check(before["events"].keys() == after["events"].keys())
    check(before["unlinked"] == after["unlinked"] and before["conflicting_links"] == after["conflicting_links"])
    additional = 0
    for uid, old in before["events"].items():
        new = after["events"][uid]
        check(set(old["blockers"]) <= set(new["blockers"]) and new["cases"] == old["cases"])
        additional += int(new["status"] == "visible" and not old["blockers"] and bool(new["blockers"]))
    return dict(after, mode="reviewed_crosscheck", evidence=lock_sha, agency=units.REGISTRY,
                screening=summary, prior_result_sha256=digest(before), linked_exclusions=len(excluded),
                prior_blockers=before["blockers"], additional_visible_exclusions=additional)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reviewed", type=Path)
    parser.add_argument("--lock-sha")
    args = parser.parse_args()
    check((args.reviewed is None) == (args.lock_sha is None), "Both review arguments required")
    result = (build(args.root)[1] if args.reviewed is None
              else reviewed(args.root, args.reviewed, args.lock_sha))
    check(args.out.resolve() == args.out.absolute(), "Linked output directory")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    units.private_folder(args.out)
    print(freeze(args.out / (result["mode"]+".json"), result))


if __name__ == "__main__":
    main()
