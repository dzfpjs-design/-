"""A second location on a sustained camera alarm. No images, alarms or I/O."""

from datetime import datetime, timedelta, timezone

from .fire_watch_focus import auxiliary
from .smoke_regions import confirmed, distinct, local
from .smoke_sequence import _aligned, _box, _unit


def _clock(serial, ordinal, pts):
    return (
        all(type(n) is int for n in (serial, ordinal, pts))
        and serial > 0
        and ordinal >= 0
        and -(1 << 63) < pts < 1 << 63
    )


def _lead(result, threshold):
    if (
        not isinstance(result, dict)
        or not _unit(threshold)
        or threshold == 0
        or result.get("alarm") is not True
        or result.get("view_stable") is not True
        or result.get("visibility") != "detail"
        or not _unit(result.get("smoke_probability"))
        or result["smoke_probability"] < threshold
        or not _unit(result.get("secondary_score"))
        or any(
            result.get(k)
            for k in (
                "signal_missing",
                "view_changed",
                "comparison_failed",
                "needs_observation",
                "observation_issue",
                "picture_issue",
            )
        )
    ):
        return None
    box = _box(result.get("box"))
    if not box or box != _box(result.get("follow_up_box")):
        return None
    area = (box[2] - box[0]) * (box[3] - box[1])
    if area <= 0.5 and result.get("category") == ("alert" if local(box) else "broad"):
        return box


def _options(result, box, threshold, excluded):
    # Preserve primary score order. A secondary box on the same patch
    # is not another target, nor a second observation of this target.
    hints = confirmed(box, result["smoke_probability"], threshold, result.get("other_primary"))
    candidates = [("primary", h["box"]) for h in hints]
    second = auxiliary(result["secondary_score"], result.get("secondary_box"), threshold)
    if second and all(distinct(second, b) for b in [box, *(h["box"] for h in hints)]):
        candidates.append(("secondary", second))
    return [
        dict(kind=kind, box=list(b)) for kind, b in candidates if all(distinct(b, old) for old in excluded)
    ]


def _neighbors(previous, current, stamp):
    if (
        not _clock(previous["serial"], previous["ordinal"], previous["pts"])
        or current["serial"] - previous["serial"] not in (0, 1)
        or current["ordinal"] <= previous["ordinal"]
        or not _aligned(_box(previous["primary"]), current["primary"], 0.5)
    ):
        return False
    then = datetime.fromisoformat(previous["at"])
    if then.utcoffset() is None:
        return False
    elapsed = (stamp.astimezone(timezone.utc) - then.astimezone(timezone.utc)) // timedelta(microseconds=1)
    media = current["pts"] - previous["pts"]
    return 0 < elapsed <= 2_000_000 and 0 < media <= 2_000_000 and abs(elapsed - media) <= 500_000


def consider(
    state, *, anchor, primary, occupied, result, threshold, stamp, sha, receipt, serial, ordinal, pts
):
    """Return a bounded JSON cursor and, at most, one two-photo review suggestion.

    Call for every ordered sample under one authorized non-blind watch. Supply
    already saved positions in occupied. Commit a hit's cursor only after its
    photo and linkage were saved. No cursor authorizes a photo or task.
    """
    first, lead = _box(primary), _lead(result, threshold)
    if (
        not first
        or not lead
        or not _aligned(lead, first, 0.5)
        or not all(isinstance(v, str) and v for v in (anchor, sha, receipt))
        or not _clock(serial, ordinal, pts)
        or not isinstance(stamp, datetime)
        or stamp.utcoffset() is None
        or not isinstance(occupied, (list, tuple))
    ):
        return None, None
    clock = result.get("media_clock")
    if clock is not None and clock != dict(ordinal=ordinal, pts_us=pts):
        return None, None
    excluded = [_box(b) for b in occupied]
    if first not in excluded or not all(excluded):
        return None, None
    frame = dict(
        anchor=anchor,
        receipt=receipt,
        serial=serial,
        ordinal=ordinal,
        pts=pts,
        at=stamp.isoformat(),
        sha=sha,
        primary=list(lead),
    )
    current = dict(frame=frame, origin=list(first), threshold=threshold, seen=[sha], shown=[])
    prior = []
    try:
        if state is not None:
            old = state["frame"]
            if (
                old["anchor"] == anchor
                and old["receipt"] == receipt
                and state["origin"] == list(first)
                and state["threshold"] == threshold
            ):
                prior = state["options"]
                seen = state["seen"]
                shown = [_box(b) for b in state["shown"]]
                if (
                    not isinstance(seen, list)
                    or not 1 <= len(seen) <= 32
                    or not all(isinstance(v, str) and v for v in seen)
                    or old["sha"] != seen[-1]
                    or sha in seen
                    or not all(shown)
                    or len(shown) > 16
                    or not isinstance(prior, list)
                    or len(prior) > 4
                    or not _neighbors(old, frame, stamp)
                ):
                    return None, None
                current["seen"] = [*seen[-31:], sha]
                current["shown"] = [list(b) for b in shown]
        excluded.extend(current["shown"])
        options = _options(result, lead, threshold, excluded)
        current["options"] = options
        for option in options:
            for candidate in prior:
                before = _box(candidate["box"])
                if (
                    before
                    and local(before)
                    and candidate["kind"] == option["kind"]
                    and distinct(before, old["primary"])
                    and distinct(option["box"], old["primary"])
                    and distinct(before, lead)
                    and all(distinct(before, b) for b in excluded)
                    and _aligned(before, option["box"], 0.5)
                ):
                    current["shown"] = [*current["shown"][-15:], list(option["box"])]
                    return current, dict(
                        kind=option["kind"],
                        box=list(option["box"]),
                        prior={**old, "box": list(before), "kind": candidate["kind"]},
                    )
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return None, None
    return current, None
