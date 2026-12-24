"""Offline custodian check of candidate sources. Never assign a plume to a fire."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path

from scripts import fire_incident_units as units
from scripts.fire_archive_groups import bearing, distance, registry
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_cohort_land import updates

DAY_MS = 86_400_000


def direction(view, lon, lat):
    """Use the same radius, spherical distance and azimuth as the original archive."""
    if not lon or not lat:
        return dict(position="unknown")
    check(all(type(v) in (float,int) and math.isfinite(v) for v in (lat,lon))
          and -90 <= lat <= 90 and -180 <= lon <= 180, "Invalid location")
    camera = dict(lon=view["station_lon"], lat=view["station_lat"])
    target = dict(lon=lon, lat=lat)
    km = distance(camera,target)
    if km == 0:
        return dict(position="at_camera", km=0)
    az = bearing(camera,target)
    delta = (az - view["center_deg"] + 180) % 360 - 180
    # Classify on full precision. Round only for display.
    where = "far" if km > 55 else "side" if abs(delta) > view["hfov"]/2 else "inside"
    return dict(position=where, km=round(km,4), offset=round(delta,4))


def candidate(feature, old=None):
    a = feature["attributes"]
    geo = feature.get("geometry") or {}
    start = a["FireDiscoveryDateTime"]
    stop = a["FireOutDateTime"]
    check(type(start) is int and start > 0 and (stop is None or type(stop) is int and stop >= start)
          and a["IsValid"]==1 and not a["IsQuarantined"] and not a["CpxID"] and not a["IsCpxChild"]
          and a["IncidentTypeCategory"]=="WF" and a["UniqueFireIdentifier"], "Check registry status")
    initial = (a["InitialLongitude"],a["InitialLatitude"])
    check(not geo or (geo.get("x") and geo.get("y")), "Incomplete mapped point")
    if old is not None:
        check(all(old[k]==a[k] for k in ("UniqueFireIdentifier","FireDiscoveryDateTime",
                                         "InitialLatitude","InitialLongitude")), "Changed registry identity")
    return dict(start=start, stop=stop, original_end=old.get("FireOutDateTime") if old else stop,
                added=old is None, name=old.get("IncidentName") if old else None,
                number=a["UniqueFireIdentifier"], initial=initial, mapped=(geo.get("x"),geo.get("y")))


def sector(view, source):
    return {k:direction(view,*source[k]) for k in ("initial","mapped")}


def inspect_view(view, catalog):
    """Preserve the original rivals, even if a later map puts them out of range."""
    uid = view["uid"]
    start, last = view["epochs"][0]*1000, view["epochs"][-1]*1000
    check(start < last and 0 < view["hfov"] <= 360 and 0 <= view["center_deg"] <= 360
          and catalog[uid]["start"]//1000==view["reported"])
    original = set(view["other"])
    missing = set(view["unplaced"])
    check(original.isdisjoint(missing) and uid not in (original | missing)
          and (original | missing) <= catalog.keys(), "Inconsistent competing identities")
    rivals = []
    for key,c in catalog.items():
        if key==uid:
            continue
        since = c["start"]
        known = key in original or key in missing
        if not start-DAY_MS <= since <= last:
            check(not known,"Conflicting registration time")
            continue
        # An amended end never silently removes an existing cue. For the old
        # archive retain the possible overlap according to either snapshot.
        end = c["stop"]
        was_over = c["original_end"] is not None and c["original_end"] < start
        if end is not None and end < start and (view["kind"]=="boundary" or was_over) and not known:
            continue
        pair = sector(view,c)
        before = pair["initial"]["position"]
        after = pair["mapped"]["position"]
        if known:
            check((key in missing)==(before=="unknown"),"Original coordinate mismatch")
        possible = any(loc in ("inside","at_camera") for loc in (before,after))
        if not known and not possible and before!="unknown" and after!="unknown":
            continue
        rivals.append(dict(uid=key, prior=since < start, original=known, unplaced=key in missing,
                           open_end=end is None, revised=end!=c["original_end"], added=c["added"],
                           possible=possible, **pair))
    rivals.sort(key=lambda v:(not v["possible"],not v["original"],catalog[v["uid"]]["start"],v["uid"]))
    return dict(**view, target=sector(view,catalog[uid]), rivals=rivals)


def overlaps(rows):
    """Report possible cross-group dependencies without replacing frozen groups."""
    seen = defaultdict(set)
    for row in rows:
        block = row["block"]
        seen[row["uid"]].add(block)
        for v in row["rivals"]:
            if v["original"] or v["possible"]:
                seen[v["uid"]].add(block)
    return {key:sorted(blocks) for key,blocks in sorted(seen.items()) if len(blocks)>1}


def inventory(views, catalog):
    rows = [inspect_view(v,catalog) for v in views]
    rivalries = [r for row in rows for r in row["rivals"]]
    unplaced = [r for r in rivalries if r["unplaced"]]
    new = [r for r in rivalries if r["possible"] and not r["original"]]
    shared = Counter(row["clip"] for row in rows)
    links = overlaps(rows)
    for row in rows:
        row["shared"] = shared[row["clip"]]>1
        row["cross_group"] = row["uid"] in links or any(
            r["uid"] in links and (r["possible"] or r["original"]) for r in row["rivals"])
    primary = [v for v in rows if v["kind"]!="extra"]
    check(len(primary)==len({v["uid"] for v in rows}),"Unbound camera")
    summary = dict(registrations=len(primary),views=len(rows),groups=len({v["block"] for v in rows}),
                   shared_windows=sum(n>1 for n in shared.values()),shared_registrations=sum(n for n in shared.values() if n>1),
                   unplaced=len(unplaced),unplaced_ids=len({r["uid"] for r in unplaced}),
                   mapped=dict(Counter(r["mapped"]["position"] for r in unplaced)),
                   additional_pairs=len(new), additional_ids=len({r["uid"] for r in new}),
                   newly_competing=sum(any(r["possible"] and not r["original"] for r in v["rivals"]) and
                                       not (v["other"] or v["unplaced"]) for v in rows),
                   prior_missing_inside=sum(r["prior"] and r["initial"]["position"]=="unknown" for r in new),
                   earlier_missing_elsewhere=sum(r["prior"] and r["initial"]["position"]=="unknown" and
                                                not r["possible"] for r in rivalries),
                   moved_inside=sum(r["initial"]["position"] in ("side","far") for r in new),
                   cross_group_ids=len(links),cross_group_blocks=len({k for group in links.values() for k in group}))
    needed = {v["uid"] for v in rows} | {r["uid"] for r in rivalries}
    identities = {k:dict(number=catalog[k]["number"],name=catalog[k]["name"],start=catalog[k]["start"])
                  for k in sorted(needed)}
    return dict(summary=summary, catalog=identities, views=rows, links=links, independent_fires=None,
                new_eligible=0, acceptance=False, field_evidence=False, training=False, registry=digest(catalog))


def build(root):
    from scripts.fire_registry_views import views
    from scripts.fire_second_angles import SITES, read
    old = {units.canonical(k):a for k,a in registry(root/"新火情留出-1221",root/"新火情补充-1222").items()}
    current = updates(root/"独立事件与封存推理-0218/发现与结案")
    check(len(old)==1700 and len(current)==1733 and old.keys() <= current.keys())
    catalog = {k:candidate(v,old.get(k)) for k,v in current.items()}
    check(len({row["number"] for row in catalog.values()})==len(catalog),"Duplicate dispatch")
    rows = views(root)
    raw = read(root/"新火情留出-1221/sites.js", SITES)
    sites = json.loads(raw.decode().split("=",1)[1].strip().rstrip(";"))
    instruments = {row["camera"] for row in rows}
    names = {}
    for site in sites.values():
        for camera, info in site.get("cams",{}).items():
            key = camera.casefold()
            if key in instruments:
                check(key not in names and info["name"],"Conflicting camera name")
                names[key] = info["name"]
    check(names.keys()==instruments)
    for row in rows:
        row["station"] = names[row["camera"]]
    return inventory(rows, catalog)

def after_review(data, path, pin):
    """Optional, after the complete cross-file export. Never read live opinions or predictions."""
    from scripts.fire_boundary_review import BINDING, SHAPE
    from scripts.fire_registry_coverage import coverage
    review = units.locked(path,pin)
    units.validate_review_records(review,BINDING,SHAPE)
    check(review["acceptance"] is review["field_evidence"] is False and review["independent_fires"] is None)
    rows = [v for v in data["views"] if v["kind"]=="boundary"]
    counts = coverage([{k:v[k] for k in ("uid","clip","epochs")} for v in rows],review)
    check(set(counts)=={r["uid"] for r in rows})
    # The group names in the blind export are anonymous. Their membership
    # must still agree in both directions with the frozen registration graph.
    blocks = {v["clip"]:v["block"] for v in rows}
    forward, reverse = {}, {}
    for case in review["cases"]:
        block, alias = blocks[case["source_sha256"]], case["group"]
        check(forward.setdefault(block,alias)==alias and reverse.setdefault(alias,block)==block,
              "Camera groups changed")
        check(case["field_evidence"] is case["acceptance"] is False)
    for row in rows:
        counts_for_view = counts[row["uid"]]
        check(counts_for_view["shared"]==row["shared"])
        row["coverage"] = counts_for_view
    data["closed_export"] = pin
    data["summary"].update(incomplete_views=sum(v["both"]<v["total"] for v in counts.values()),
                           multi_box=sum(v["multiple"] for v in counts.values()))


def main():
    import os
    from scripts.fire_registry_report import render

    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--closed", type=Path, help="Completed boundary export only")
    p.add_argument("--export-sha", help="Independently retained approved export digest")
    args = p.parse_args()
    check(bool(args.closed)==bool(args.export_sha), "Supply the complete export and its digest together")
    check(args.output.resolve()==args.output.absolute() and args.root.resolve()==args.root.absolute(),
          "Choose a direct path")
    base = args.root.resolve()
    target = args.output
    check(base!=target and not base.is_relative_to(target), "Use a separate output directory")
    target.mkdir(parents=True,mode=0o700,exist_ok=True)
    private_folder(target)
    data = build(base)
    if args.closed:
        check(not args.closed.resolve().is_relative_to(target.resolve()), "Keep the review archive separate")
        after_review(data, args.closed, args.export_sha)
    fingerprint = freeze(target/"registry.json",data)
    render(data,target/"火场归属核对.html")
    print(data["summary"],fingerprint)


if __name__=="__main__":
    main()
