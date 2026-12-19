"""Offline visibility of additional camera cues under three first-frame displays."""

from collections import defaultdict

from scripts.fire_refine_metrics import _located

POLICIES = ("time", "previous", "anchor")


def _cues(rows, method):
    streams = defaultdict(list)
    for r in rows:
        streams[r.get("event"), r["group"]].append(r)
    for key in sorted(streams, key=repr):
        last_stamp = previous = None
        for r in sorted(streams[key], key=lambda row: row["stamp"]):
            stamp, item = r["stamp"], r[method]
            if last_stamp == stamp:
                raise ValueError("Duplicate frame time within event and camera")
            if last_stamp is not None and stamp - last_stamp > 150:
                previous = None
            last_stamp = stamp
            if (
                r["alarm"]
                or r["follow"]
                or r["current"]
                or not item["ready"]
                or not r.get("good", True)
                or r.get("state", "ok") != "ok"
            ):
                previous = None
                continue
            box = item["extra"]
            if not box:
                continue
            if len(box) != 4 or not (
                0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1
            ):
                raise ValueError("Expected normalized nonempty xyxy cue")
            recent = previous is not None and stamp - previous[0] <= 300
            yield r, box, previous[1] if recent else None
            previous = stamp, box


def _overlap(a, b):
    return all(max(a[i], b[i]) < min(a[i + 2], b[i + 2]) for i in (0, 1))


def analyze(rows, method):
    """Group before looking at marks. All positions and event losses refer to extra cues only.

    Recent splits are consecutive available cues within 300 s with IoU < 0.50.
    Nearby splits are their positive-area-overlap subset. Drift counts splits
    caused solely by the anchor constraint, resetting the anchor at each split.
    """
    rows = list(rows)
    strategies = {
        k: dict(groups=0, located=0, stale=0, lost_frames=[]) for k in POLICIES
    }
    scores = dict(
        frames=len(rows),
        extras=0,
        annotated=sum(bool(r.get("boxes")) for r in rows),
        annotated_extras=0,
        located=0,
        recent_splits=0,
        nearby_splits=0,
        drift=0,
        strategies=strategies,
        acceptance=False,
        field_evidence=False,
    )
    heads = {}
    boundaries = {k: {} for k in POLICIES}
    events = set()
    retained = {k: set() for k in POLICIES}
    for r, box, prev in _cues(rows, method):
        scores["extras"] += 1
        adjacent = prev is not None and _located(box, [prev])
        anchored = adjacent and _located(box, [heads["anchor"][1]])
        if prev is not None and not adjacent:
            scores["recent_splits"] += 1
            scores["nearby_splits"] += int(_overlap(box, prev))
        scores["drift"] += int(adjacent and not anchored)
        joins = dict(time=prev is not None, previous=adjacent, anchor=anchored)
        for k, joined in joins.items():
            if not joined:
                heads[k] = r["stamp"], box
                strategies[k]["groups"] += 1
            # Keep a retrospective pair. Its second member was unavailable
            # until it was observed and must never be used to score latency.
            group = strategies[k]["groups"]
            key = r.get("event"), r["group"], r["stamp"]
            boundaries[k].setdefault(group, [key, key])[1] = key

        # Charge a hidden hit even if an older box would still point to the
        # same plume. Check only the references hit by this cue on this image.
        refs = r.get("boxes", [])
        scores["annotated_extras"] += int(bool(refs))
        targets = [ref for ref in refs if _located(box, [ref])]
        if not targets:
            continue
        scores["located"] += 1
        event, lag = r.get("event"), r.get("lag")
        early = event is not None and lag is not None and 0 <= lag <= 60
        if early:
            events.add(event)
        for k, joined in joins.items():
            result = strategies[k]
            if not joined:
                result["located"] += 1
                if early:
                    retained[k].add(event)
                continue
            stamp, first = heads[k]
            stale = not _located(first, targets)
            result["stale"] += int(stale)
            result["lost_frames"].append(
                dict(
                    event=event,
                    group=r["group"],
                    stamp=r["stamp"],
                    lag=lag,
                    head=stamp,
                    stale=stale,
                )
            )

    scores["events_60"] = len(events)
    for k, result in strategies.items():
        endpoints = {key for pair in boundaries[k].values() for key in pair}
        middle = sum(
            (lost["event"], lost["group"], lost["stamp"]) not in endpoints
            for lost in result["lost_frames"]
        )
        result["endpoints"] = len(endpoints)
        result["middle_hits"] = middle
        result["endpoint_hits"] = scores["located"] - middle
        result["merged"] = scores["extras"] - result["groups"]
        result["events_60"] = len(retained[k])
        result["lost_events_60"] = sorted(events - retained[k], key=repr)
    return scores


def replay(root, encoded, site, previous, micro, archive, output):
    """Recompute the development comparison from frozen archive predictions only."""
    from scripts.fire_feature_maps import seal
    from scripts.fire_refine_assess import report, run
    from scripts.fire_refine_burden import INPUTS, measure, source, VARIANTS
    from scripts.fire_refine_data import code, read, require

    primary = "699dde75110bccc0e636bd871b9e13687d31ccf565be1387cd6fb93bff9b53a8"
    controls = "4751b0b307f9f51e3790f84213b812ead040befbe23ed491471f41709616b399"
    ref = read(archive, "results", primary)
    check = read(archive / "controls", "report", controls)
    require(check["inputs"] == INPUTS and check["selection"] == ref["selected"])
    pin, records = run(
        root, encoded, site, previous, micro, archive, ref["mps"], ref["cpu"]
    )
    require(pin == primary)
    groups = report.datasets(root, encoded)
    for name in ("timeline", "days"):
        bases = report.original(previous / "compression", name, groups[name][1])
        for base, row in zip(bases, records[name], strict=True):
            row["good"] = base["good"]

    streams, counts = measure(
        source(root), archive, "mps", check["base"], check["forecasts"][0]
    )
    require(counts == check["mps"])
    streams["all"] = [r for rows in streams.values() for r in rows]
    results = {}
    for key, rows in (streams | records).items():
        methods = {m: analyze(rows, m) for m in VARIANTS}
        if key in streams:
            require(
                all(
                    d["extras"] == counts[key]["methods"][k]["added"]
                    for k, d in methods.items()
                )
            )
        results[key] = methods

    return seal(
        output,
        dict(
            primary=primary,
            controls=controls,
            device="mps",
            scripts=code("fire_cue_drift", "fire_refine_metrics", "fire_refine_burden"),
            acceptance=False,
            field_evidence=False,
            scores=results,
        ),
    )


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "encoded", "site", "previous", "micro", "archive", "output"):
        parser.add_argument(name, type=Path)
    print(replay(**vars(parser.parse_args())))
