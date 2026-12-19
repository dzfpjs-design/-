"""Development replay counts. An image timestamp does not measure alert delivery."""

from fractions import Fraction


def _located(box, refs):
    # Keep decimal edge cases at exactly IoU 0.50 on the inclusive side.
    if not box or not refs:
        return False
    x, y, r, b = (Fraction(str(v)) for v in box)
    for ref in refs:
        left, top, right, bottom = (Fraction(str(v)) for v in ref)
        shared = max(0, min(r, right) - max(x, left)) * max(
            0, min(b, bottom) - max(y, top)
        )
        if shared and 3 * shared >= (r - x) * (b - y) + (right - left) * (bottom - top):
            return True
    return False


def _cue(row, method):
    return row["current"] if method == "current" else row[method]["total"]


def _figures(rows, method, prior=None):
    marked = [r for r in rows if r["boxes"]]
    found = [r for r in marked if _located(_cue(r, method), r["boxes"])]
    extra = [] if method == "current" else [r for r in rows if r[method]["extra"]]
    result = dict(
        indicated=sum(bool(_cue(r, method)) for r in rows),
        marked_indicated=sum(bool(_cue(r, method)) for r in marked),
        located=len(found),
        extra=len(extra),
        extra_located=sum(_located(r[method]["extra"], r["boxes"]) for r in extra),
    )
    if method != "current":
        # A missing model input does not invalidate a box shown by the baseline.
        result["unavailable"] = sum(not r[method]["ready"] for r in rows)
        result["marked_unavailable"] = sum(not r[method]["ready"] for r in marked)
        if prior is not None:
            result["unavailable_events"] = len(
                {r["event"] for r in marked}
                - {r["event"] for r in marked if r[method]["ready"]}
            )
    if prior is not None:
        result.update(
            events=len({r["event"] for r in found}),
            clean_events=len(
                {r["event"] for r in found if (r["event"], r["group"]) not in prior}
            ),
        )
    return result


def _window(rows, methods, prior=None):
    annotated = sum(bool(r["boxes"]) for r in rows)
    result = dict(
        frames=len(rows),
        annotated=annotated,
        unannotated=len(rows) - annotated,
        methods={m: _figures(rows, m, prior[m] if prior else None) for m in methods},
    )
    if prior is not None:
        result["annotated_events"] = len({r["event"] for r in rows if r["boxes"]})
    return result


def _burden(rows, methods):
    # Count only incremental operator work. No false-positive label is inferred.
    ordered = sorted(rows, key=lambda r: r["stamp"])
    report = {}
    for method in methods:
        previous = {}
        runs = added = 0
        for row in ordered:
            if not row[method]["extra"]:
                continue
            key = (row.get("event"), row["group"])
            if key not in previous or row["stamp"] - previous[key] > 300:
                runs += 1
            added += 1
            previous[key] = row["stamp"]
        report[method] = dict(
            added=added,
            runs=runs,
            unavailable=sum(not r[method]["ready"] for r in rows),
        )
    return dict(
        frames=len(rows), alarms=sum(bool(r["alarm"]) for r in rows), methods=report
    )


def evaluate(records: dict[str, list[dict]], methods: list[str]) -> dict:
    """Compare shown boxes per image and per event using one clock across cameras."""
    names = ("current", *methods)
    if len(set(names)) != len(names):
        raise ValueError("Provide unique candidate names, excluding current")
    whole = records["timeline"]
    events = {r["event"] for r in whole}
    annotated = {r["event"] for r in whole if r["boxes"]}
    early = [r for r in whole if 0 <= r["lag"] < 60]
    edge = [r for r in whole if r["lag"] == 60]
    inclusive = early + edge
    within = {r["event"] for r in inclusive if r["boxes"]}
    prior = {
        m: {
            (r["event"], r["group"])
            for r in whole
            if r["lag"] < 0 and (r["alarm"] or r["follow"] or _cue(r, m))
        }
        for m in names
    }
    first = _window(early, names, prior)
    boundary = _window(edge, names, prior)
    combined = _window(inclusive, names, prior)
    for m in names:
        at_60 = boundary["methods"][m]
        for key in ("events", "clean_events"):
            at_60["added_" + key] = (
                combined["methods"][m][key] - first["methods"][m][key]
            )
    return dict(
        acceptance=False,
        field_evidence=False,
        events=dict(
            all=len(events),
            annotated=len(annotated),
            unannotated=len(events - annotated),
            annotated_within_60=len(within),
            without_annotation_within_60=len(events - within),
        ),
        timeline=_window(whole, names, prior),
        early=first,
        edge=boundary,
        inclusive=combined,
        additional=_window(records["additional"], names),
        before=_burden([r for r in whole if r["before"]], methods),
        days=_burden(records["days"], methods),
    )
