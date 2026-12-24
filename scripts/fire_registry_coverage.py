"""Measure independent viewing coverage, without making any smoke or identity claims."""

from collections import defaultdict

from scripts.fire_blind_infer import check
from scripts.fire_blind_time import valid_seconds
from scripts.fire_incident_units import canonical, fields, pin


def _windows(views):
    grouped = defaultdict(list)
    identities = set()
    for row in views:
        fields(row, "uid clip epochs")
        uid, epochs = canonical(row["uid"]), row["epochs"]
        check(uid == row["uid"] and uid not in identities, "Duplicate or noncanonical registration")
        identities.add(uid)
        check(isinstance(epochs, list) and len(epochs) == 60
              and all(type(t) is int and valid_seconds(t) for t in epochs)
              and all(b // 60 == a // 60 + 1 for a, b in zip(epochs, epochs[1:])),
              "Expected a complete 60-minute registration clock")
        grouped[pin(row["clip"])].append(row)
    return grouped


def _clock(case, rows):
    # Rebuild the exact union. Adjacent but disjoint registrations cannot
    # belong to one merged window. Preserve irregular exposure seconds.
    epochs = set()
    for row in sorted(rows, key=lambda r: r["epochs"][0]):
        check(not epochs or not epochs.isdisjoint(row["epochs"]), "Disconnected camera windows")
        epochs.update(row["epochs"])
    times = sorted(epochs)
    start, offsets = case["start_epoch"], case["times"]
    check(type(start) is int and start == times[0] and all(type(t) is int for t in offsets)
          and offsets == [t - start for t in times]
          and all(b // 60 == a // 60 + 1 for a, b in zip(times, times[1:])),
          "Review clock does not match the merged camera windows")
    return times


def _marks(case, times):
    reviews = case["reviews"]
    check(case["decision"] in ("agreement", "adjudicated")
          and {"a", "b"} <= reviews.keys() <= {"a", "b", "judge"}
          and (case["decision"] != "adjudicated" or "judge" in reviews),
          "Missing independent reviews or adjudication")
    seen = {}
    multiple = set()
    for role, record in reviews.items():
        check(record["state"] == "done", "Unfinished review")
        answer = record["answer"]
        indices = answer.get("seen")
        check(isinstance(indices, list) and indices
              and all(type(i) is int and 0 <= i < len(times) for i in indices)
              and indices == sorted(set(indices)), "Invalid acknowledged frame indices")
        seen[role] = {times[i] for i in indices}
        # Retain a multi-box warning even if the adjudicator chose one box.
        if len(answer["boxes"]) > 1:
            multiple.add(times[answer["first"]])
        for mark in answer.get("followup", []):
            if len(mark["boxes"]) > 1:
                multiple.add(times[mark["frame"]])
    return seen["a"] & seen["b"], multiple


def coverage(views, review):
    """Join pinned registration windows to a closed, validate_review_records-checked export.

    The caller supplies the full trusted inventory. Acknowledged frames show
    viewing progress only. Neither shared coverage nor box counts assign a fire.
    """
    groups = _windows(views)
    check(groups and review["cases"], "Missing review windows")
    result = {}
    for case in review["cases"]:
        rows = groups.pop(pin(case["source_sha256"]), None)
        check(rows, "Duplicate or unbound camera window")
        times = _clock(case, rows)
        both, multiple = _marks(case, times)
        for row in rows:
            epochs = row["epochs"]
            result[row["uid"]] = dict(
                total=len(epochs), both=len(both.intersection(epochs)),
                first_gap=next((t for t in epochs if t not in both), None),
                shared=len(rows) > 1, multiple=not multiple.isdisjoint(epochs),
            )
    check(not groups, "Missing reviewed camera window")
    return result
