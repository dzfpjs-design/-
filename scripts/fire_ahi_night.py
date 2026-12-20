"""Track unresolved recent night heat through a co-registered cloud interruption.

This development replay cannot alert, certify a hit, or promote past pixels to current evidence.
"""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts import fire_ahi_background as archive, fire_cluster_eval as groups
from scripts import fire_cloud_evaluate as cloud, fire_satellite_match_night as night

SCOPES = ("region", "ocean")


def require(value, message="Unexpected night replay input"):
    if not value:
        raise ValueError(message)


def when(stamp):
    result = datetime.fromisoformat(stamp)
    require(result.utcoffset() is not None, "Require actual, zoned row clocks")
    return result


def interrupted(frames, mask):
    """Return the last actual observation, never a synthetic observation at mask time."""
    require(len(frames) == 3)
    end = frames[-1]
    require(mask["utc"] == end["observed_at"], "Cloud field and scan are not aligned")
    if end["anomaly"] is True or end["daylight"] != "night":
        return None
    if end["quality"] not in ("usable", "suspect", "possibly_obscured"):
        return None
    if end["quality"] == "suspect" and "background_radius_px" not in end:
        return None  # Sun glint and water have no contextual heat test.
    obscured = end["quality"] == "possibly_obscured"
    cloudy = mask["ecm_quality"] == 0 and mask["ecm"] in (2, 3)
    if not (obscured or cloudy):
        return None
    clock = when(end["observed_at"])
    # Step back only through the two immediately preceding scans at this pixel.
    for frame in reversed(frames[:-1]):
        earlier = when(frame["observed_at"])
        if not 540 <= (clock - earlier).total_seconds() <= 660:
            break
        if frame["daylight"] != "night" or frame["quality"] not in ("usable", "suspect", "possibly_obscured"):
            break
        if frame["anomaly"] is True and frame["quality"] == "usable":
            return frame["observed_at"]
        clock = earlier
    return None


def predict(base, scans, slots, box, masks):
    require(list(slots) == list(scans) and len(slots) == 3)
    result = []
    for x in range(box[0], box[1] + 1):
        for y in range(box[2], box[3] + 1):
            readings = groups._series(base, scans, x, y)
            frames = [readings[slot] for slot in slots]
            end = frames[-1]
            mask = masks[x, y]
            require(end["bt07_k"] == mask["b07"] and end["bt13_k"] == mask["b13"])
            require(end["quality"] == mask["quality"] and end["daylight"] == "night")
            history = interrupted(frames, mask)
            supports = [cloud.spectral_support(grid, x, y) for _, grid in scans.values()]
            prior = cloud.supplemental(end, mask["ecm"], mask["ecm_quality"], supports)
            result.append(dict(x=x, y=y, stamp=end["observed_at"], primary=prior["alert"],
                               spectral=prior["revisit"], cloud=prior["cloudy"],
                               previous_hot=history, status=end["quality"]))
    return result


def lock(directory, clouds, out, matrix):
    predictions = {}
    for name, day, slots, _, _, region, ocean in cloud.CASES:
        root = directory if name == "development" else clouds
        box = (region[0], ocean[1], min(region[2], ocean[2]), max(region[3], ocean[3]))
        base, scans = groups._read_scans(root, day, slots, box)
        require(matrix[name]["day"] == day and matrix[name]["slots"] == list(slots))
        predictions[name] = {}
        for scope, area in zip(SCOPES, (region, ocean), strict=True):
            # Only the original AHI scan and same-scan NOAA quality fields enter this branch.
            fields = ("utc", "ecm", "ecm_quality", "quality", "b07", "b13")
            inputs = matrix[name][scope]
            masks = {(r["x"], r["y"]): {k: r[k] for k in fields} for r in inputs}
            require(len(masks) == len(inputs))
            rows = predict(base, scans, slots, area, masks)
            require(len(rows) == len(inputs))
            predictions[name][scope] = rows
    files = (__file__, groups.__file__, cloud.__file__, archive.thermal.__file__, night.__file__)
    pin = archive.freeze(out / "night-predictions.json", dict(
        sources={Path(f).name: sha256(Path(f).read_bytes()).hexdigest() for f in files},
        snapshots=predictions, cloud=groups.CLOUD_HASH, acceptance=False, field_evidence=False))
    return predictions, pin


def count_parts(cells):
    return len(groups.groups({(0, x, y) for x, y in cells}))


def evaluate(rows, frozen):
    values = {(v["x"], v["y"]): v for v in frozen}
    require(len(rows) == len(values) == len(frozen))
    blocked, hits, spectral, known, distant = set(), set(), set(), set(), set()
    for item in rows:
        p = item["x"], item["y"]
        ref = values[p]
        require(item["primary"] == ref["alert"] and item["spectral"] == ref["revisit"])
        require(ref["cloudy"] == item["cloud"] and item["stamp"] == ref["utc"])
        if ref["reference_count"]:
            known.add(p)
        if not ref["adjacent"]:
            distant.add(p)
        if item["primary"]:
            hits.add(p)
        if item["spectral"]:
            spectral.add(p)
        if item["previous_hot"] is not None:
            blocked.add(p)
    require(not blocked & hits)
    added = blocked - spectral
    return dict(
        area=len(rows), reference=len(known), primary_hits=len(known & hits),
        primary_positions=len(hits), spectral_positions=len(spectral), spectral_hits=len(known & spectral),
        references_covered_by_cloud_flag=sum(values[p]["cloudy"] for p in known),
        history_positions=len(blocked), history_reference=len(blocked & known),
        already_in_spectral=len(blocked & spectral), additional=len(added),
        additional_reference=len(added & known), additional_components=count_parts(added),
        additional_without_exact_support=len(added - known), distant_cells=len(distant),
        distant_additional=len(added & distant), reference_parts=count_parts(known),
        reference_parts_with_history=sum(
            any((x, y) in blocked for _, x, y in part)
            for part in groups.groups({(0, x, y) for x, y in known})),
    )


def diagnosis(directory, frozen, records):
    # These two later scans and every polar field below are retrospective diagnostics only.
    info = night.diagnose(directory)
    case, day, slots, _, _, _, _ = cloud.CASES[0]
    require(case == "development" and slots[-1] == "1300")
    events = groups._history(directory, groups._projection(directory))
    repeated, fixed = groups.recurrence(events, day)
    references = {(v["x"], v["y"]): v for v in frozen if v["reference_count"]}
    predictions = {(v["x"], v["y"]): v for v in records}
    require(len(references) == info["summary"]["cells"] == 22)
    details = []
    for row in info["details"]:
        p = row["x"], row["y"]
        frame = row["frames"][2]
        now = when(frame["observed_at"])
        require(now == when(predictions[p]["stamp"]))
        evidence = row["reference"]
        require(len(evidence) == references[p]["reference_count"])
        offsets = [abs((now - datetime.strptime(day + ref["clock"], "%Y-%m-%d%H%M")
                        .replace(tzinfo=timezone.utc)).total_seconds()) for ref in evidence]
        require(max(offsets) <= groups.polar.MAX_SECONDS)
        earlier = [r["observed_at"] for r in row["frames"][:2] if r["anomaly"] is True]
        later = [r["observed_at"] for r in row["frames"][3:] if r["anomaly"] is True]
        last = predictions[p]["previous_hot"]
        require(not last or last in earlier)
        details.append(dict(
            pixel=p, previous=earlier, later=later, interrupted=last, repeated=p in repeated, fixed=p in fixed,
            independent_cloud_pct=references[p]["mod06_pct"], ecm=references[p]["ecm"],
            ecm_quality=references[p]["ecm_quality"], skew=max(offsets), references=len(evidence),
            dn=row["dn"], frames=row["frames"], applied=row["diagnostic"],
            lags=[round(abs((when(r["observed_at"]) - now).total_seconds()), 3) for r in row["frames"]],
            max_offset=max(ref["offset_m"] for ref in evidence)))
    return dict(
        raw=info["summary"], details=details,
        failed_combinations=dict(Counter("+".join(r["applied"]["failed"]) for r in details)),
        by_time=dict(Counter(("before" if r["previous"] else "none")
                             + ("_after" if r["later"] else "_none") for r in details)),
        repeated=sum(r["repeated"] for r in details), fixed=sum(r["fixed"] for r in details),
        cloud_both=sum(r["ecm_quality"] == 0 and r["ecm"] in (2, 3)
                       and r["independent_cloud_pct"] == 100 for r in details),
        max_skew=max(r["skew"] for r in details), max_offset=max(r["max_offset"] for r in details),
        spectral_gap_k=[min(r["applied"]["tests_k"]["delta"]["value"] for r in details),
                        max(r["applied"]["tests_k"]["delta"]["value"] for r in details)])


def run(directory, clouds, out):
    require(directory.is_dir() and clouds.is_dir())
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not out.is_symlink() and not out.stat().st_mode & 0o077)
    raw = (clouds / "comparison.json").read_bytes()
    require(sha256(raw).hexdigest() == groups.CLOUD_HASH)
    matrix = json.loads(raw)
    forecasts, pin = lock(directory, clouds, out, matrix)
    counts = {key: {area: evaluate(rows, matrix[key][area]) for area, rows in scenes.items()}
              for key, scenes in forecasts.items()}
    require([counts[n]["region"]["primary_hits"] for n, *_ in cloud.CASES] == [0, 7, 22])
    require([counts[n]["region"]["reference"] for n, *_ in cloud.CASES] == [22, 55, 56])
    report = diagnosis(directory, matrix["development"]["region"], forecasts["development"]["region"])
    return archive.freeze(out / "night-results.json", dict(
        prediction=pin, metrics=counts, diagnostic=report, acceptance=False, field_evidence=False,
        independent_incidents=None, bench_only=True))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
