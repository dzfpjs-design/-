"""Registry, camera-day and sampling audit only. No pixels, reviews or predictions."""
from collections import Counter
from pathlib import Path

from scripts import fire_archive_groups, fire_incident_units as units, fire_opened_crosscheck
from scripts.fire_blind_infer import check, digest
from scripts.fire_second_angles import dependency_index


def clock(epochs, reported):
    """Measure all capture intervals intersecting each side of registry discovery."""
    check(epochs and epochs[0] <= reported-600 and epochs[-1] >= reported+600
          and all(a < b for a, b in zip(epochs, epochs[1:])), "Invalid registration window")
    gaps = [b-a for a, b in zip(epochs, epochs[1:]) if a < reported+600 and b > reported-600]
    return dict(frames=len(epochs), seconds_before=reported-epochs[0],
                seconds_after=epochs[-1]-reported,
                max_gap_pm60=max(b-a for a, b in zip(epochs, epochs[1:])
                                 if a < reported+60 and b > reported-60),
                max_gap_pm600=max(gaps), over_minute_pm600=sum(g > 60 for g in gaps))


def inventory(captures, parents, extras, known, records):
    check(captures and captures.keys() == parents.keys(), "Different archive cohort")
    ids, _, opened_days = known
    by_id = {units.canonical(row["IrwinID"]): row for row in records}
    dispatch = units.identities(records, [c["identity"] for c in captures.values()])
    rows, keys = {}, {}
    primary_days = set()
    for source, capture in captures.items():
        meta = parents[source]
        uid, camera = capture["identity"], capture["station"]
        check(uid == meta["identity"] and camera == meta["station"]
              and capture["block"] == meta["old"] and capture["dispatch"] == dispatch[uid],
              "Capture identity mismatch")
        stamp = by_id[uid]["FireDiscoveryDateTime"]/1000
        days = {(camera, units.utc_day(t)) for t in capture["epochs"]}
        primary_days.update(days)
        # A locationless report is a potential exposure, not a shared line of sight.
        keys[source] = {("block", meta["block"]), ("fire", uid)}
        keys[source].update(("fire", other) for other in meta["others"])
        keys[source].update(("day", day) for day in days)
        rows[source] = dict(
            clock=clock(capture["epochs"], stamp), utc_days=len(days),
            neighbors=len(meta["others"]), unlocated=len(meta["unplaced"]),
            registered_id_overlap=uid in ids,
            neighbor_overlap=not ids.isdisjoint(meta["others"]),
            unlocated_overlap=not ids.isdisjoint(meta["unplaced"]),
            camera_day_overlap=not days.isdisjoint(opened_days), extra_day_overlap=False,
        )
    seen = set(captures)
    for parent, source, days in extras:
        check(parent in rows and source not in seen and days, "Invalid additional view")
        seen.add(source)
        keys[parent].update(("day", day) for day in days)
        rows[parent]["extra_day_overlap"] |= not opened_days.isdisjoint(days)

    components = []
    for source in sorted(keys):
        if "component" in rows[source]:
            continue
        group = fire_opened_crosscheck.propagate(keys, {source})
        component = digest(sorted(group))
        components.append(len(group))
        exposed = any(hit for s in group for key, hit in rows[s].items() if key.endswith("_overlap"))
        for s in group:
            rows[s].update(component=component, excluded_by_known_exposure=exposed)
    values = rows.values()
    def counts(items):
        return {str(k): v for k, v in sorted(Counter(items).items())}

    return dict(
        original_views=len(rows), registrations=len(dispatch), extra_views=len(extras),
        cameras=len({c["station"] for c in captures.values()}), camera_days=len(primary_days),
        crossing_utc_midnight=sum(r["utc_days"] > 1 for r in values),
        archive_groups=len({c["block"] for c in captures.values()}),
        dependency_groups=len(components), group_sizes=counts(components),
        neighbor_views=sum(bool(r["neighbors"]) for r in values),
        unlocated_views=sum(bool(r["unlocated"]) for r in values),
        no_other_candidates=sum(not r["neighbors"] and not r["unlocated"] for r in values),
        known_exclusions=sum(r["excluded_by_known_exposure"] for r in values),
        max_gap_pm60=counts(r["clock"]["max_gap_pm60"] for r in values),
        max_gap_pm600=counts(r["clock"]["max_gap_pm600"] for r in values),
        clips=rows, independent_fires=None, first_smoke=None, training_overlap_cleared=False,
        acceptance=False, field_evidence=False,
    )


def report(root):
    """Use locked metadata only. Keep the source-keyed detail in private storage."""
    root = Path(root)
    records = fire_archive_groups.registry(root/"新火情留出-1221", root/"新火情补充-1222")
    parents, extras = dependency_index(root)
    return inventory(units.capture_index(root), parents, extras,
                     fire_opened_crosscheck.opened(root), list(records.values()))


def start_times(captures, parents, extras, registry):
    """Screen whole components by time, without inferring training provenance.

    Use the beginning of the UTC day if that is the only bound for another angle.
    Include possible fires even when their positions cannot be verified.
    """
    from datetime import datetime, timezone

    check(captures.keys() == parents.keys())
    start = {}
    for source, clip in captures.items():
        context = parents[source]
        possible = {clip["identity"]} | context["others"] | context["unplaced"]
        first = min(registry[k]["FireDiscoveryDateTime"]/1000 for k in possible)
        start[source] = min(clip["epochs"][0], first)
    for parent, _, days in extras:
        check(parent in start and days)
        for _, day in days:
            t = datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
            start[parent] = min(start[parent], t)
    return start


def version_window(captures, parents, extras, registry, clips, release_epoch):
    check(captures.keys() == clips.keys())
    start = start_times(captures, parents, extras, registry)
    groups = {row["component"] for row in clips.values()}
    for source, row in clips.items():
        if start[source] <= release_epoch or row["excluded_by_known_exposure"]:
            groups.discard(row["component"])
    safe = [v for v in clips.values() if v["component"] in groups]
    return dict(first_frame_later=sum(v["epochs"][0] > release_epoch for v in captures.values()),
                later_components=len(groups), views_in_later_components=len(safe),
                without_other_candidates=sum(not (v["neighbors"] or v["unlocated"]) for v in safe))


def sage_image(evidence):
    """Read only the content-addressed model layer. Never extract or run the image."""
    from datetime import datetime
    import hashlib
    import tarfile
    from scripts.fire_occurrence_source import verified_json

    catalog = verified_json(evidence/"ecr-repo.txt",
                            "c46ed8d09bd747da18d0bdf9885972ee0611515c31e6e1911df2cef95e276d16")
    app, = (a for a in catalog["data"] if a["id"] == "iperezx/wildfire-smoke-detection:0.8.0")
    check(app["source"]["git_commit"] == "32273a95912ce62a6300566eb1a236fb2e3e56b5")
    top = verified_json(evidence/"ecr-index.json",
                        "daca764ed3005d8af9cade3456991335c7ba5295583b56b4cf1f9fe467b7c4ba")
    platform, = (p for p in top["manifests"] if p["platform"]["os"] == "linux"
                 and p["platform"]["architecture"] == "amd64")
    manifest = verified_json(evidence/"ecr-manifest.json", platform["digest"].removeprefix("sha256:"))
    meta = verified_json(evidence/"ecr-config.json", manifest["config"]["digest"].removeprefix("sha256:"))
    history = [step for step in meta["history"] if not step.get("empty_layer")]
    expected, = (layer for step, layer in zip(history, manifest["layers"], strict=True)
                 if "model.onnx" in step["created_by"])
    layer = evidence/"ecr-layer.tgz"
    with layer.open("rb") as f:
        check(layer.stat().st_size == expected["size"]
              and "sha256:" + hashlib.file_digest(f,"sha256").hexdigest() == expected["digest"],
              "Unexpected image layer")
        f.seek(0)
        with tarfile.open(mode="r|gz", fileobj=f) as image:
            hashes = [hashlib.file_digest(image.extractfile(entry),"sha256").hexdigest()
                      for entry in image if entry.isfile() and entry.name == "src/model.onnx"
                      and entry.size == 222140990]
    check(hashes == [units.WEIGHTS[0]], "Different SmokeyNet weights")
    built = datetime.fromisoformat(meta["created"])
    check(built >= datetime.fromisoformat(app["time_created"]))
    return built, platform["digest"]


def dated_report(root, evidence):
    """Attach independently checkable release dates to a private inventory."""
    from datetime import datetime
    from hashlib import sha256
    from scripts.fire_occurrence_source import verified_json

    root, evidence = Path(root), Path(evidence)
    summary = report(root)
    captures = units.capture_index(root)
    parents, extras = dependency_index(root)
    agency = units.registry(root)
    ids = units.identities(agency, [v["identity"] for v in captures.values()])
    check(all(ids[v["identity"]] == v["dispatch"] for v in captures.values()))
    registry = {units.canonical(r["IrwinID"]): r for r in agency}
    dates = {}
    for name, pin, model in (
        ("primary", "26db2e3ada01c01e65d74c3487ee7c76eb31dc6d28808fef525c396682538d86", units.WEIGHTS[1]),
        ("secondary", "b9df2223b1321db00e9dacdf8ae740a6ae41bef8a25244aac600c7cc3a395c52", units.WEIGHTS[2]),
    ):
        info = verified_json(evidence/(name+".json"), pin)
        version = info["lastCommit"]
        check(info["lfs"]["oid"] == model and info["lfs"]["size"] == info["size"]
              and version["id"] in info["url"], "Unexpected model release")
        published = datetime.fromisoformat(version["date"])
        check(published.utcoffset() is not None)
        dates[name] = dict(version_window(captures, parents, extras, registry, summary["clips"],
                                          published.timestamp()), released=version["date"], weight=model)
    headers = verified_json(evidence/"smokeynet.json",
                            "69632d9227b20af2949bed73ab058e5140a0054e74659da6410ed872d0b67713")
    model = root/"SmokeyNet/smokeynet.onnx"
    check(int(headers["content-length"]) == model.stat().st_size
          and sha256(model.read_bytes()).hexdigest() == units.WEIGHTS[0])
    built, manifest = sage_image(evidence)
    dates["smokeynet"] = dict(version_window(captures, parents, extras, registry, summary["clips"],
                                              built.timestamp()), built=built.isoformat(),
                              weight=units.WEIGHTS[0], manifest=manifest,
                              server_modified=headers["last-modified"])
    cutoff = max([built] + [datetime.fromisoformat(dates[k]["released"]) for k in ("primary","secondary")])
    joint = version_window(captures, parents, extras, registry, summary["clips"], cutoff.timestamp())
    return dict(summary, model_dates=dates, all_weights_before_capture=joint)


TIMING_PIN = "ab9fc7cbc6f3877682a4794d1f91e03b412655bef2ad75312969d74947d3d42c"


def timing_strata(timing, review, scored):
    from scripts.fire_cohort_land import score_bins
    bins = {}
    for source, status in timing["views"].items():
        phase = "after" if status["group_after_release"] else "unconfirmed"
        name = ("shared_" if status["shared_with_prior"] else "new_") + phase
        bins.setdefault(name,[]).append(source)
    return dict(comparison=digest(scored), timing=digest(timing), by_timing=score_bins(bins,review,scored),
                independent_fires=None, acceptance=False, field_evidence=False, training_overlap_cleared=False)


def boundary_timing(root):
    """Join old and new groups before comparing them with dated model releases."""
    from datetime import datetime
    from scripts.fire_boundary_review import BINDING, FOLDER, INVENTORY, windows
    from scripts.fire_cohort_land import updates
    reference = root/"独立事件与封存推理-0218"
    dated = units.locked(reference/"版本与候选组.json",
                         "d8e63d0685f6800af9ef596a21765a7b986f36658ba649ab50c0f0cbdb5b94e9")
    data = units.locked(root/FOLDER/"inventory.json",INVENTORY)
    registry = {units.canonical(x["IrwinID"]):x for x in units.registry(root)}
    parents, extras = dependency_index(root)
    prior = start_times(units.capture_index(root), parents, extras, registry)
    starts, excluded, components = {}, set(), {}
    for src, stamp in prior.items():
        block = data["prior_blocks"][parents[src]["identity"]]
        prior_info = dated["clips"][src]
        check(components.setdefault(prior_info["component"],block) == block,
              "Previous dependency split")
        starts[block] = min(stamp, starts.get(block,stamp))
        if prior_info["excluded_by_known_exposure"]:
            excluded.add(block)
    old = set(starts)
    fresh = updates(reference/"发现与结案")
    for w in data["windows"]:
        block, context = w["block"], w["context"]
        related = {w["uid"], *context["unplaced"], *(r["id"] for r in context["other"])}
        stamp = min(w["epochs"][0], *(fresh[i]["attributes"]["FireDiscoveryDateTime"]/1000
                                     for i in related))
        starts[block] = min(stamp,starts.get(block,stamp))
    views = {clip.digest:item["block"] for item,clip in windows(root,verify_bytes=False)}
    check(digest([INVENTORY,list(views)]) == BINDING)
    times = [datetime.fromisoformat(v.get("released") or v["built"]).timestamp()
             for v in dated["model_dates"].values()]
    check(len(times)==3)
    later = {g for g,t in starts.items() if t > max(times)} - excluded
    return dict(archive=BINDING, prior_projected_groups=len(old), joint_groups=len(starts),
                additional_groups=len(starts.keys()-old), latest_release=max(times),
                groups_after_release=len(later), additional_after_release=len(later-old),
                views={k:dict(shared_with_prior=g in old, group_after_release=g in later)
                       for k,g in views.items()}, independent_fires=None, field_evidence=False,
                training_overlap_cleared=False, acceptance=False)


if __name__ == "__main__":
    import argparse
    from scripts.fire_blind_infer import freeze
    from scripts.fire_blind_server import private_folder

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--boundary", action="store_true", help="Use the pinned prior evidence with the new windows")
    args = parser.parse_args()
    private_folder(args.out.parent)
    if args.boundary:
        check(args.evidence.resolve() == (args.root/"独立事件与封存推理-0218/版本依据").resolve())
        data = boundary_timing(args.root)
        print("Joint groups", data["joint_groups"], "inventory",freeze(args.out,data))
        raise SystemExit(0)
    data = dated_report(args.root, args.evidence)
    print("Registrations", data["registrations"], "components", data["dependency_groups"],
          "inventory", freeze(args.out, data))
