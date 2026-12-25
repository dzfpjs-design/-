"""Second, metadata-only cohort. No smoke labels, predictions or release of footage."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import json
from pathlib import Path
from zlib import crc32

from scripts import fire_projectx_hold as first
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

OFFICIAL = "594bb6aed09b5cf20c0cf1bab106ab17c2682588b7f60e2461873a1b7dd9d380"
SELECTION = "1f09db7e2e0f556848133b8be200ef933f9fe374776c4e939e2f43f382b7a03f"
ORIGINALS = "201c6b12cd7a604eae4ead32b16375ed07956d74d448b9575d0bafb443e43513"
LIMIT = 192 * 1024**2


def load(path, pin):
    check(path.is_file() and not path.is_symlink())
    data = path.read_bytes()
    check(sha256(data).hexdigest() == pin, "Unexpected metadata version")
    return json.loads(data)


def cohort(folder):
    path = folder / "hold.json"
    blocked = first.selection(path)
    hold = load(path, first.PLAN)
    records = load(folder / "index.json", hold["index_sha"])["metadata"]
    index = {row["clip"]:row for row in records}
    check(len(records) == len(index) == 490)
    official = load(folder / "official.json", OFFICIAL)
    agencies = {row["attributes"]["IrwinID"].strip("{}").lower():row for row in official}
    check(len(agencies) == len(official))
    groups, clips, seen = {}, {}, set()
    for g in hold["groups"]:
        if not g["review_first"] or g["perimeter"]:
            continue
        key = g["group"]
        check(key not in groups and key not in blocked.values() and not g["quarantine"])
        event, = g["possible"]
        check(g["candidate_ids"] == [event] and event not in seen)
        seen.add(event)
        registration = agencies[event]
        agency = registration["attributes"]
        check(agency["IncidentTypeCategory"] == "WF" and not agency["CpxID"] and agency["IsValid"])
        groups[key] = dict(event=event, agency=agency["UniqueFireIdentifier"],
                           family=g["clips"], first=g["review_first"])
        for clip in g["review_first"]:
            check(clip not in clips and clip not in blocked and clip in g["clips"])
            row = index[clip]
            check(row["irwin"] == event and row["matches"] == [event] and not row["flags"]
                  and row["lag"] == 0 and row["agency"] == agency["UniqueFireIdentifier"])
            clips[clip] = key
    check(len(groups) == len(seen) == 49 and len(clips) == 61)
    check(len({g["agency"] for g in groups.values()}) == len(groups))
    return dict(plan=first.PLAN, official=OFFICIAL, index=hold["index_sha"], groups=groups,
                clips=clips, training=False, acceptance=False, field_evidence=False, blind_score=False)


def acquire_one(folder, catalog, item, key, group, download):
    info, end = item
    stamp, mp4, mkv = (folder / (key+ext) for ext in (".json", ".mp4", ".mkv"))
    check(not any(p.is_symlink() for p in (stamp, mp4, mkv)))
    check(not (mp4.exists() and mkv.exists()))
    if stamp.exists():
        path = mkv if mkv.exists() else mp4
        check(path.is_file() and path.stat().st_size == info.file_size, "Lost an original")
        raw = path.read_bytes()
    else:
        raw = first.read_one(folder, catalog, item, download, allow_matroska=True)
        path = mkv if first.is_matroska(raw) else mp4
        check(not (mp4 if path == mkv else mkv).exists())
        if path.exists():
            check(path.is_file() and path.read_bytes() == raw)
        else:
            publish(path, raw)
    check(len(raw) == info.file_size and crc32(raw) == info.CRC)
    check(first.is_matroska(raw) if path == mkv else raw[4:8] == b"ftyp")
    entry = dict(group=group, sha256=sha256(raw).hexdigest(), size=len(raw),
                 start=info.header_offset, stop=end, crc=info.CRC)
    freeze(stamp, entry)
    return entry


def acquire(folder, catalog, out, download=False):
    private_folder(out)
    selection = cohort(folder)
    part, items = first.members(catalog, selection["clips"], limit=LIMIT)
    selection["catalog"] = part[3]
    check(digest(selection) == SELECTION)
    freeze(out / "selection.json", selection)
    # Never replace a good receipt or publish a partial set as a complete cohort.
    records = {}
    errors = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(acquire_one, out, part, items[k], k, group, download):k
                for k,group in sorted(selection["clips"].items(), key=lambda x:items[x[0]][0].file_size)}
        for job in as_completed(jobs):
            k = jobs[job]
            try:
                records[k] = job.result()
            except Exception as exc:
                errors.append(k)
                print("incomplete", k[:12], type(exc).__name__, flush=True)
            else:
                print("verified", len(records), k[:12], records[k]["size"], flush=True)
    check(not errors and records.keys() == items.keys(), f"Incomplete set: {len(errors)}")
    check(len({r["sha256"] for r in records.values()}) == len(records), "Repeated recording")
    manifest = dict(selection=SELECTION, records=records, acceptance=False, blind_score=False)
    check(digest(manifest) == ORIGINALS, "Archive or acquisition metadata changed")
    freeze(out / "originals.json", manifest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("folder", "catalog", "out"):
        p.add_argument(arg, type=Path)
    p.add_argument("--download", action="store_true")
    a = p.parse_args()
    acquire(a.folder, a.catalog, a.out, a.download)
