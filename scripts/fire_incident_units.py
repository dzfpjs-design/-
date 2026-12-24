"""Conservative offline camera-to-incident evidence accounting. Never certifies a release."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import UUID

from scripts import fire_blind_intervals as intervals
from scripts.fire_archive_clips import CLIPS, chronology
from scripts.fire_blind_archive import HOLDOUT
from scripts.fire_blind_infer import ARMS, check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_blind_time import difference, plus, valid_seconds

ORIGIN = "dd232b4eedebf3a3881ad57bf9ff3e75bd9562b853a072dec89f036e871b0648"
REGISTRY = "cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3"
CITE_AGENCY = "83bd65760f7d603a5dc22b5a48249d22a253925dd376c8facbf2eee906574f9e"
WEIGHTS = [
    "15b1d3759e7859a36f03fd1363ddc7e51a5811d58d6299f2d4b306b42954b8b5",
    "a57792ebf357366d93c1ab01f9e9054c306ed2fad6cddf8df5fc2bd2df9005bf",
    "a79cedbe557230f2e16af2a3506cd524dcb6afd2a8fdd9c1c5b9173b5d8c94e6",
]


def fields(obj, names):
    check(
        isinstance(obj, dict) and set(obj) == set(names.split()),
        "Unexpected evidence fields",
    )


def pin(value):
    check(
        isinstance(value, str)
        and re.fullmatch("[a-f0-9]{64}", value)
        and int(value, 16) > 0,
        "Invalid digest",
    )
    return value


def unique(items):
    data = dict(items)
    check(len(data) == len(items), "Duplicate JSON key")
    return data


def read(path, expected):
    check(path.is_file() and not path.is_symlink(), "Missing immutable file")
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == pin(expected), "Source changed")
    return raw


def locked(path, expected):
    data = json.loads(read(path, expected), object_pairs_hook=unique)
    digest(data)
    return data


def canonical(value):
    check(isinstance(value, str) and UUID(value).int > 0, "Invalid IRWIN")
    return str(UUID(value))


def development_registry(root):
    # Preserve the historic baseline and its existing inputs.
    return locked(root / "事故核对/WFIGS-geo/wfigs.json", REGISTRY)


def merge_registries(batches):
    """One WFIGS identity may occur in overlapping queries. Never pick a winner."""
    merged = {}
    for batch in batches:
        seen = set()
        for row in batch:
            uid = canonical(row["IrwinID"])
            check(uid not in seen, "Duplicate IRWIN within one snapshot")
            seen.add(uid)
            # OBJECTID is local to the service. Only the legacy export adds
            # geometry columns. All common agency fields must agree exactly.
            record = {k: v for k, v in row.items()
                      if k not in ("OBJECTID", "mapLatitude", "mapLongitude")}
            record["IrwinID"] = uid
            previous = merged.setdefault(uid, record)
            if previous is not record:
                check(digest(previous) == digest(record), "Conflicting WFIGS identity")
    # Different IRWINs sharing a dispatch number must survive this merge so
    # identities() rejects either claim without rejecting unrelated incidents.
    return list(merged.values())


def registry(root):
    """Review-time identities only. No media, review answers, scores or network."""
    def source(path, expected):
        check(path.resolve() == path.absolute(), "Linked agency source")
        return locked(path, expected)

    pack = source(root / "林区远景细节-1222/同视场分组/holdout.json", HOLDOUT)
    first, more, late = pack["registry"]
    initial = root / "新火情留出-1221"
    camera = [
        *source(initial / "events.json", first)["response"]["features"],
        *source(initial / "extra.json", more),
        *source(root / "新火情补充-1222/late.json", late)["features"],
    ]
    check(len(camera) == 1700, "Incomplete camera registry")
    batches = [development_registry(root), [f["attributes"] for f in camera]]
    agencies = root / "火场反查与同刻前序-0204/agencies"
    ledger = source(agencies / "api.json", CITE_AGENCY)
    for name, entry in ledger.items():
        if re.fullmatch(r"wf-[a-f0-9]{16}\.json", name):
            result = source(agencies / name, entry["sha256"])
            check(not result.get("exceededTransferLimit"), "Incomplete WFIGS query")
            batches.append([f["attributes"] for f in result["features"]])
    check(len(batches) == 6, "Missing CITE-R registry")
    return merge_registries(batches)


def identities(rows, needed):
    identifiers = {canonical(i) for i in needed}
    selected = {}
    for row in rows:
        value = row.get("IrwinID")
        if not value:
            continue
        uid = canonical(value)
        if uid not in identifiers:
            continue
        code = row["UniqueFireIdentifier"]
        check(
            uid not in selected
            and type(row["IsValid"]) is int
            and row["IsValid"] == 1
            and row["IncidentTypeCategory"] == "WF"
            and not row["CpxID"]
            and code
            and sum(r["UniqueFireIdentifier"] == code for r in rows) == 1,
            "Not a unique agency fire",
        )
        selected[uid] = code
    check(selected.keys() == identifiers, "Unregistered incident")
    return selected


def development(root):
    from scripts.fire_origin import guard

    ledger = locked(root / "独立火情溯源/事件与画面.json", ORIGIN)
    events = ledger["events"]
    guard(events)
    ids = identities(development_registry(root), [e["irwin"] for e in events])
    cases = []
    for event in events:
        uid = canonical(event["irwin"])
        check(ids[uid] == event["dispatch"])
        observations = []
        for view in event["views"]:
            frames = view["frames"]
            for frame in frames:
                path = root / frame["path"]
                check(path.resolve().is_relative_to(root.resolve()))
                read(path, frame["sha256"])
            first = min((f["stamp"] for f in frames if f["box"]), default=None)
            observations.append(
                dict(view=view["group"], photos=len(frames), first_box=first)
            )
        cases.append(
            dict(
                irwin=uid,
                dispatch=ids[uid],
                views=observations,
                unresolved_alternates=len(event["withheld"]),
                reason="opened_development",
            )
        )
    return dict(
        mode="development",
        origin=ORIGIN,
        agency=REGISTRY,
        registered=len(ids),
        views=sum(len(c["views"]) for c in cases),
        photos=sum(v["photos"] for c in cases for v in c["views"]),
        multi_camera=sum(len(c["views"]) > 1 for c in cases),
        events=cases,
        independent_fires=None,
        new_eligible=0,
        acceptance=False,
        field_evidence=False,
    )


def camera(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value))
    return value.casefold()


def utc_day(stamp):
    check(valid_seconds(stamp))
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def exposure(record):
    return (camera(record["camera"]), utc_day(record["epoch"]))


def opened(root):
    """A custodian cannot remove these known exposures by omitting usage rows."""
    ledger = locked(root / "独立火情溯源/事件与画面.json", ORIGIN)
    ids = set()
    frames = set()
    days = set()
    for event in ledger["events"]:
        ids.update(canonical(r["irwin"]) for r in [event, *event["withheld"]])
        for view in event["views"]:
            station = camera(view["group"].split("_", 2)[2])
            for frame in view["frames"]:
                frames.add(pin(frame["sha256"]))
                days.add((station, utc_day(frame["stamp"])))
    return ids, frames, days


def blockers(used, views, known):
    """Only exclude known conflicts. Missing provenance is never proof of disjointness."""
    fields(used, "weights development calibration")
    weights = used["weights"]
    check(isinstance(weights, dict) and weights.keys() <= set(WEIGHTS))
    check(
        all(
            isinstance(rows, list)
            for rows in [*weights.values(), used["development"], used["calibration"]]
        )
    )
    reasons = set()
    if (
        weights.keys() != set(WEIGHTS)
        or not all(weights.values())
        or not used["development"]
        or not used["calibration"]
    ):
        reasons.add("usage_missing")
    events, frames, days = map(set, known)
    files = set()
    blocks = set()
    for records in [*weights.values(), used["development"], used["calibration"]]:
        for u in records:
            fields(u, "irwin source_sha256 frame_sha256 camera epoch group")
            frames.add(pin(u["frame_sha256"]))
            files.add(pin(u["source_sha256"]))
            days.add(exposure(u))
            check(
                isinstance(u["group"], str) and re.fullmatch("[a-f0-9]{32}", u["group"])
            )
            blocks.add(u["group"])
            if u["irwin"] is not None:
                events.add(canonical(u["irwin"]))
            else:
                reasons.add("unresolved_usage_identity")
    for v in views:
        if v["irwin"] in events:
            reasons.add("incident_overlap")
        if v["case"]["source_sha256"] in files:
            reasons.add("source_overlap")
        if v["case"]["group"] in blocks:
            reasons.add("dependency_overlap")
        for row in v["rows"]:
            if pin(row["sha256"]) in frames:
                reasons.add("frame_overlap")
            if (v["camera"], utc_day(row["epoch"])) in days:
                reasons.add("camera_day_overlap")
    return sorted(reasons)


def incident(views, scored, used, known, quarantined_sources=(), *, disputed=False):
    """Use one global first-visible clock. A later camera never restarts the minute."""
    reasons = blockers(used, views, known)
    if any(v["case"]["source_sha256"] in quarantined_sources for v in views):
        reasons = sorted(set(reasons) | {"dependency_overlap"})
    if disputed:
        reasons = sorted(set(reasons) | {"identity_conflict"})
    visible = [v["case"] for v in views if v["case"]["answer"]["verdict"] == "smoke"]
    ids = sorted(v["case"]["id"] for v in views)
    if not visible:
        return dict(cases=ids, status="no_confirmed_smoke", blockers=reasons)
    origin = min(c["first_visible_epoch"] for c in visible)
    clears = [c["last_clear_epoch"] for c in visible]
    floor = None if None in clears else min(clears)
    timing = set()
    if floor is None:
        timing.add("unbounded_start")
    elif difference(origin, floor) > 60:
        timing.add("wide_start")
    if any(v["case"]["answer"]["verdict"] == "uncertain" for v in views):
        timing.add("unresolved_view")
    for c in visible:
        if c["first_visible_epoch"] > plus(origin, 60):
            continue
        times = [plus(c["start_epoch"], t) for t in c["times"]]
        if times[-1] < plus(origin, 60):
            timing.add("truncated")
        if any(
            a < plus(origin, 60) and b > origin and difference(b, a) > 60
            for a, b in zip(times, times[1:])
        ):
            timing.add("sampling_gap")
        if any(
            r["epoch"] <= plus(origin, 60) and r["verdict"] not in ("smoke", "clear")
            for r in c["first_minute"]
        ):
            timing.add("missing_truth")
    arms = {}
    for name in ARMS:
        matches = []
        available = False
        for c in visible:
            rec = scored["details"][c["id"]]
            check(rec["first"] == c["first_visible_epoch"])
            metric = rec["all"][name]
            if rec["first"] > plus(origin, 60):
                continue
            available |= any(
                r["epoch"] <= plus(origin, 60) and r[name] is not None
                for v in views
                if v["case"]["id"] == c["id"]
                for r in v["rows"]
                if r["epoch"]
                in {m["epoch"] for m in c["first_minute"] if m["verdict"] == "smoke"}
            )
            if metric["iou50"] is not None:
                matches.append(plus(rec["first"], metric["iou50"]))
        hit = min(matches, default=None)
        delay = difference(hit, origin) if hit is not None else None
        upper = (
            difference(hit, floor) if hit is not None and floor is not None else None
        )
        status = (
            "quarantined"
            if reasons
            else "unavailable"
            if not available
            else "unresolved"
            if timing
            else "no_match"
            if hit is None or delay > 60
            else "crosses_60"
            if upper > 60
            else "within_bound"
        )
        arms[name] = dict(
            status=status, from_first_visible=delay, from_last_clear=upper
        )
    return dict(
        cases=ids,
        status="visible",
        first_visible=origin,
        last_clear=floor,
        blockers=reasons,
        timing=sorted(timing),
        arms=arms,
    )


def capture_index(root):
    """Original HPWREN time axis and selected registration, never pixels or review answers."""
    pack = locked(root / "林区远景细节-1222/同视场分组/holdout.json", HOLDOUT)
    clips = locked(root / "首分钟候选复查-1220/archive/index.json", CLIPS)
    prior = {v["stem"]: v["sha256"] for v in clips}
    check(len(prior) == len(clips) == 86 and pack["clips"] == CLIPS)
    result = {}
    for event in pack["events"]:
        source, stem = pin(event["sha256"]), event["stem"]
        check(source not in result and event["visible_smoke"] is None
              and event["first_visible"] is None and event["acceptance"] is False
              and event["field_evidence"] is False)
        if stem in prior:
            check(prior.pop(stem) == source)
            base = root / "新火情留出-1221"
        else:
            base = root / "新火情补充-1222"
        path = base / "clocks" / (stem + ".txt")
        check(path.resolve() == path.absolute(), "Invalid original clock")
        stamps = chronology(read(path, event["clock"]), event["day"],
                            int(stem.rsplit("_Q", 1)[1]), event["reported"])
        result[source] = dict(
            epochs=stamps, station=camera(event["instrument"]),
            identity=canonical(event["irwin"]), dispatch=event["official_id"],
            block=pack["blocks"][event["irwin"]],
        )
    check(not prior and len(result) == ARCHIVE_SHAPE[0], "Incomplete capture records")
    return result


def join(snapshot, scored, links, packets, agency, used, known, *, quarantined_sources=(), captures=None):
    fields(used, "weights development calibration")
    check(isinstance(used["weights"], dict))
    usage_ids = []
    for records in [
        *used["weights"].values(),
        used["development"],
        used["calibration"],
    ]:
        check(isinstance(records, list))
        for record in records:
            fields(record, "irwin source_sha256 frame_sha256 camera epoch group")
            if record["irwin"] is not None:
                usage_ids.append(record["irwin"])
    identities(agency, usage_ids)
    cases = {c["id"]: c for c in snapshot["cases"]}
    check(
        len(cases) == len(snapshot["cases"])
        and cases.keys() == links.keys() == packets.keys(),
        "Missing or duplicate view",
    )
    ids = identities(
        agency, [x["irwin"] for x in links.values() if x["irwin"] is not None]
    )
    seen_media = set()
    seen_frames = set()
    seen_clock = set()
    by_event = defaultdict(list)
    unresolved = []
    conflicts, disputed = [], set()
    blocks, inverse = {}, {}
    if captures is not None:
        check({c["source_sha256"] for c in cases.values()} == captures.keys(), "Changed camera archive")
    for key, c in cases.items():
        link = links[key]
        fields(link, "irwin dispatch camera source_sha256 epoch frame_sha256")
        source = pin(link["source_sha256"])
        station = camera(link["camera"])
        check(
            source == c["source_sha256"] and source not in seen_media,
            "Duplicated or reassigned footage",
        )
        seen_media.add(source)
        rows = packets[key]
        if captures is not None:
            original = captures[source]
            check(station == original["station"], "Camera does not match original footage")
            check([row["epoch"] for row in rows] == original["epochs"]
                  and [plus(c["start_epoch"], t) for t in c["times"]] == original["epochs"],
                  "Camera clock does not match original footage")
            block, alias = original["block"], c["group"]
            check(blocks.setdefault(block, alias) == alias and inverse.setdefault(alias, block) == block,
                  "Camera dependency block changed")
        check(
            link["epoch"]
            == (
                c["first_visible_epoch"]
                if c["first_visible_epoch"] is not None
                else c["start_epoch"]
            )
        )
        check(
            any(
                row["epoch"] == link["epoch"]
                and row["sha256"] == pin(link["frame_sha256"])
                for row in rows
            ),
            "Wrong evidence frame",
        )
        for row in rows:
            frame = pin(row["sha256"])
            when = station, row["epoch"]
            check(
                frame not in seen_frames and when not in seen_clock,
                "Duplicate capture or split camera",
            )
            seen_frames.add(frame)
            seen_clock.add(when)
        if link["irwin"] is None:
            check(link["dispatch"] is None)
            unresolved.append(key)
            if captures is not None:
                disputed.add(original["identity"])
            continue
        uid = canonical(link["irwin"])
        check(ids[uid] == link["dispatch"], "Agency identifier conflict")
        if captures is not None and (uid != original["identity"] or link["dispatch"] != original["dispatch"]):
            # Keep the corrected and original claims for dependency screening.
            # Neither proves which fire the footage shows; a reassigned view
            # cannot establish (or restart) a different incident's clock.
            conflicts.append(key)
            unresolved.append(key)
            disputed.update((uid, original["identity"]))
            continue
        by_event[uid].append(dict(case=c, irwin=uid, camera=station, rows=rows))
    events = {
        uid: incident(members, scored, used, known, quarantined_sources, disputed=uid in disputed)
        for uid, members in by_event.items()
    }
    visible = [v for v in events.values() if v["status"] == "visible"]
    return dict(
        authority_link_certification=None,
        usage_completeness=None,
        blockers=dict(Counter(reason for v in visible for reason in v["blockers"])),
        registered=len(events),
        views=len(cases),
        unlinked=sorted(unresolved),
        conflicting_links=sorted(conflicts),
        events=events,
        visible=len(visible),
        status_counts={
            a: dict(Counter(v["arms"][a]["status"] for v in visible)) for a in ARMS
        },
        independent_fires=None,
        notification_seconds=None,
        acceptance=False,
        field_evidence=False,
    )


ARCHIVE_SHAPE = (113, 41)


def check_export(review):
    """The original incident matcher only accepts its own ordered, frozen inputs."""
    validate_review_records(review, HOLDOUT, ARCHIVE_SHAPE)


def validate_review_records(review, binding, shape):
    """Recompute review decisions and require a trusted caller-supplied collection binding."""
    base = "seal field_evidence acceptance cases independent_fires"
    if "allow_model_access" in review:
        check(review["allow_model_access"] is True, "Review only")
        base += " allow_model_access"
    fields(review, base)
    cases = []
    for c in review["cases"]:
        fields(
            c,
            "group id times field_evidence acceptance decision answer reviews source_sha256 start_epoch first_visible_epoch first_minute last_clear_epoch gap_seconds",
        )
        cases.append({k: c[k] for k in ("id", "group", "times")})
        actors = c["reviews"]
        check(set(actors) in ({"a", "b"}, {"a", "b", "judge"}))
        for record in actors.values():
            fields(record, "state version answer saved_at")
            check(
                record["state"] == "done"
                and type(record["version"]) is int
                and record["version"] > 0
            )
            # Recheck the saved answer, including follow-up clocks and seen frame coverage.
            intervals.store._validate(
                dict(
                    answer=record["answer"],
                    submit=True,
                    request_id="0" * 32,
                    version=record["version"] - 1,
                ),
                c["times"],
                legacy=binding == HOLDOUT and "followup" not in record["answer"],
            )
        decision, answer = intervals.store._decision(actors)
        check(
            decision in ("agreement", "adjudicated")
            and decision == c["decision"]
            and answer == c["answer"]
        )
    check(
        cases == sorted(cases, key=lambda c: c["id"])
        and (len(cases), len({c["group"] for c in cases})) == shape
        and review["seal"] == digest([binding, cases]),
        "Unsupported archive binding",
    )


def reviewed(root, folder, lock_sha):
    private_folder(folder)
    lock = locked(folder / "incident-lock.json", lock_sha)
    fields(lock, "export comparison plan usage links")
    data = {k: locked(folder / (k + ".json"), v) for k, v in lock.items()}
    review = data["export"]
    check_export(review)
    plan = data["plan"]
    recipe = plan["recipe"]
    check(
        recipe["arms"] == list(ARMS)
        and recipe["weights"] == WEIGHTS
        and recipe["thresholds"] == [0.9, 0.5]
    )
    scored = intervals._checked_score(folder, review)
    check(digest(scored) == digest(data["comparison"]) and scored["mode"] == "reviewed")
    packets = {
        c["id"]: intervals.cached(folder, intervals._sequence(c), digest(plan))
        for c in review["cases"]
    }
    result = join(
        review,
        scored,
        data["links"],
        packets,
        registry(root),
        data["usage"],
        opened(root),
        captures=capture_index(root),
    )
    return dict(
        result,
        mode="reviewed_diagnostic",
        evidence=lock_sha,
        agency=REGISTRY,
        agency_supplements=dict(camera_manifest=HOLDOUT, cite_index=CITE_AGENCY),
        known_development=ORIGIN,
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--reviewed", type=Path)
    parser.add_argument("--lock-sha")
    args = parser.parse_args()
    check(bool(args.reviewed) == bool(args.lock_sha))
    result = (
        development(args.root)
        if not args.reviewed
        else reviewed(args.root, args.reviewed, args.lock_sha)
    )
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_folder(args.out)
    print(freeze(args.out / (result["mode"] + ".json"), result))


if __name__ == "__main__":
    main()
