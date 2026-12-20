"""Link recurring localized *reports* on an open intake. Never infer continuous video."""

from datetime import datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

from PIL import Image

from .contracts import digest
from .fire_sparse import background, same_scene
from .observation_integrity import CHECK_ERRORS
from .smoke_sequence import _aligned, _box, _unit

_MAX_GAP = timedelta(seconds=75)
_MIN_READS = 3
_OVERLAP = 0.65


def _region(item):
    box = _box(item.get("box"))
    score, secondary = item.get("smoke_probability"), item.get("secondary_score")
    if (
        not box
        or max(box[2] - box[0], box[3] - box[1]) > 0.15
        or not _unit(score)
        or score < 0.2
        or not _unit(secondary)
        or item.get("visibility") != "detail"
        or item.get("observation_issue") not in (None, "single_frame")
        or any(
            item.get(k)
            for k in (
                "view_changed",
                "signal_missing",
                "learned",
                "other_primary",
                "comparison_failed",
            )
        )
        or item.get("alarm")
        and (item.get("category") != "alert" or _box(item.get("follow_up_box")) != box)
    ):
        return None
    if secondary >= 0.5:
        other = _box(item.get("secondary_box"))
        if not other or not _aligned(box, other, 0.25):
            return None
    return list(box)


def _scene(raw):
    # Retain no intermediate thumbnails. A small gradient signature can veto
    # changes of view; endpoint photos are compared independently on intake.
    detail = background(raw)
    if not detail:
        return None
    shape, image = detail
    values = list(image.resize((17, 9)).tobytes())
    bits = sum(
        1 << i
        for i in range(len(values) - 1)
        if i % 17 != 16 and values[i] > values[i + 1]
    )
    return [*shape, str(bits)]


def _near(a, b):
    return a and b and a[:2] == b[:2] and (int(a[2]) ^ int(b[2])).bit_count() <= 16


def _seal(row):
    return digest(["camera-poll-area-v1", row])


def track(data, scope, batch, results):
    """Every poll, even a non-alarm, must still show the same unambiguous small area."""
    prior = data.pop("poll_area", None)
    if not scope or getattr(batch, "interruption", None):
        return
    try:
        from .industry_incidents import MERGE_WINDOW

        box = _region(results[0])
        if not box or not data.get("referral_view"):
            return
        scope = digest([scope, data["referral_view"]])
        first = batch[0][0]
        seen = set()
        when = None
        for (stamp, raw), result in zip(batch, results, strict=True):
            if when is not None and stamp <= when:
                return
            when = stamp
            other = _region(result)
            if not other or not _aligned(box, other, _OVERLAP):
                return
            key = sha256(raw).hexdigest()
            if key in seen:
                return
            seen.add(key)
        scene = _scene(batch[0][1])
        if not scene or any(not _near(scene, _scene(raw)) for _, raw in batch[1:]):
            return
        end = batch[-1][0]
        if end < first or end - first > timedelta(seconds=12):
            return
        previous = prior.get("state") if isinstance(prior, dict) else None
        if (
            previous
            and prior["seal"] == _seal(previous)
            and previous["scope"] == scope
            and timedelta(0)
            < first - datetime.fromisoformat(previous["at"])
            <= _MAX_GAP
            and end - datetime.fromisoformat(previous["start"]) < MERGE_WINDOW
            and _near(scene, previous["scene"])
            and len(previous["seen"]) + len(seen) <= 180
            and not seen.intersection(previous["seen"])
            and all(
                _aligned(other, previous["anchor"], _OVERLAP)
                for other in map(_region, results)
            )
            and previous["receipt"] != data["receipt"]
        ):
            value = dict(previous, reads=previous["reads"] + 1)
            seen.update(previous["seen"])
        else:
            value = dict(
                scope=scope,
                track=digest([scope, data["receipt"], box, first.isoformat()]),
                scene=scene,
                start=first.isoformat(),
                anchor=box,
                reads=1,
                previous=None,
            )
        # Reject replay of an intermediate image, even after several reads.
        # Keep bounded hashes, never the original frames, across polls.
        value.update(
            receipt=data["receipt"],
            at=end.isoformat(),
            seen=sorted(seen),
            latest=sorted(sha256(raw).hexdigest() for _, raw in batch),
        )
        data["poll_area"] = dict(state=value, seal=_seal(value))
    except CHECK_ERRORS + (AttributeError, OverflowError, Image.DecompressionBombError):
        # Missing or corrupt optional evidence must not block a primary alarm.
        return


def _binding(signal, receipt, sha, marker, area):
    return digest(["poll-report-v1", signal, receipt, sha, marker, area])


def attach(data, signal, sha, marker):
    state = data.get("poll_area")
    if not state or sha not in state["state"]["latest"]:
        return {}
    current = state["state"]
    area = {k: current[k] for k in ("track", "reads", "previous")}
    current["previous"] = signal
    state["seal"] = _seal(current)
    return dict(
        poll_area=area, poll_key=_binding(signal, data["receipt"], sha, marker, area)
    )


def pending(db, p, app, row, sign, previous):
    from .fire_alarm_areas import checked
    from .fire_notice import authenticated, marker
    from .industry_camera_reports import _ACTION, _photo
    from .industry_incidents import (
        MERGE_WINDOW,
        _camera_history,
        _frame_audit,
        _incident,
    )
    from .industry_observation import _grants, _reading
    from .industry_video import _row
    from .models import Observation
    from .services import scoped

    if (
        row.status != "pending"
        or row.accepted_by
        or row.history
        or row.created_by != p.user_id
        or row.release_id != app["release_id"]
        or sign.get("supplement_request")
        or sign.get("delayed")
    ):
        return False
    try:
        signal = sign["signal_id"]
        tip = _frame_audit(db, p, signal, "industry.video.frame")
        if not tip.get("poll_area") or tip["poll_area"]["previous"] != previous:
            return False
        case = _incident(db, row)
        if case and case.reports:
            return False
        grant = db.scalar(_grants(p, app).filter_by(id=sign["grant_id"], bound=True))
        if not grant or grant.version != sign["grant_version"]:
            return False
        watch = _row(db, p, grant)
        if not watch or not watch.enabled or watch.data.get("continuous"):
            return False
        history = list(db.scalars(_camera_history(db, p, row, sign).limit(16)))
        if (
            not history
            or len(history) >= 16
            or history[0] != previous
            or signal in history
        ):
            return False
        records = {}
        for key in dict.fromkeys((signal, previous, history[-1])):
            frame = (
                tip
                if key == signal
                else _frame_audit(db, p, key, "industry.video.frame")
            )
            if (
                frame.get("category") != "alert"
                or frame.get("supplement_task")
                or frame.get("view_changed")
                or frame.get("segment_batch") is not None
            ):
                return False
            area = frame["poll_area"]
            photo = _frame_audit(db, p, key, _ACTION)
            if (
                area["track"] != tip["poll_area"]["track"]
                or frame["poll_key"]
                != _binding(
                    key, frame["receipt"], photo["sha"], marker(watch, grant), area
                )
                or len(checked(watch, grant, key, photo, frame)) != 1
            ):
                return False
            obs = scoped(db, Observation, key, p)
            reading = _reading(db, p, grant, obs)
            if not reading or not authenticated(db, p, app, grant, obs, reading):
                return False
            scene = background(_photo(db, p, photo["image"], photo["sha"])[1])
            records[key] = (
                obs.observed_at,
                area["reads"],
                _box(frame["box"]),
                scene,
                photo["sha"],
            )
        at, count, box, scene, sha = records[signal]
        began, initial, *_ = records[history[-1]]
        return bool(
            began <= records[previous][0] < at < began + MERGE_WINDOW
            and count > records[previous][1] >= initial
            and count - initial + 1 >= _MIN_READS
            and all(
                sha != old
                and _aligned(box, other, _OVERLAP)
                and same_scene(scene, image)
                for key, (_, _, other, image, old) in records.items()
                if key != signal
            )
        )
    except CHECK_ERRORS + (AttributeError, OverflowError, Image.DecompressionBombError):
        return False


def verified_area(db, row, key):
    """Verify the original operator's report, independent of who is viewing it."""
    from .industry_camera_reports import _ACTION
    from .industry_incidents import _frame_audit

    actor = SimpleNamespace(workspace_id=row.workspace_id, user_id=row.created_by)
    frame = _frame_audit(db, actor, key, "industry.video.frame")
    photo = _frame_audit(db, actor, key, _ACTION)
    area = frame["poll_area"]
    if not area["track"] or frame["poll_key"] != _binding(
        key, frame["receipt"], photo["sha"], frame["alarm_watch"], area
    ):
        raise ValueError("Unverified alarm history")
    return area


def authorized_history(db, p, row):
    """Only the original and its linked, still-authorized poll alarms, for visual comparison."""
    from sqlalchemy import select
    from .industry_automation import IndustryAlarm
    from .industry_incidents import MERGE_WINDOW
    from .models import Audit, Observation, now

    at = now()
    if (
        row.status == "completed"
        or not timedelta(0) <= at - row.created_at < MERGE_WINDOW
    ):
        return None
    scope = (
        Audit.workspace_id == p.workspace_id,
        Audit.object_id == row.id,
        Audit.data["app_id"].as_string() == row.app_id,
        Audit.data["source_kind"].as_string() == "camera",
    )
    linked = (Audit.action == "industry.alert.linked") & (
        Audit.data["association"].as_string() == "recurring_camera_area"
    )
    ids = select(Audit.data["signal_id"].as_string()).where(
        *scope, linked | (Audit.action == "industry.alert.created")
    )
    exists = select(Audit.id).where(*scope, linked).exists()
    return (
        select(Observation)
        .join(IndustryAlarm, IndustryAlarm.signal_id == Observation.id)
        .where(
            exists,
            Observation.workspace_id == p.workspace_id,
            IndustryAlarm.workspace_id == p.workspace_id,
            IndustryAlarm.task_id == row.id,
            IndustryAlarm.release_id == row.release_id,
            Observation.observed_at > at - MERGE_WINDOW,
            Observation.id.in_(ids),
        )
    )


def attach_history(db, p, app, row, evidence, alarm_ids, origin, current):
    from .fire_alarm_areas import display
    from .fire_notice import history
    from .industry_camera_reports import references

    older = history(db, p, app, row, poll=True)
    if not older:
        return
    photos = references(db, p, row, older)
    archive = []
    for item in older:
        key = item["observation_id"]
        if key not in photos or key in current:
            continue
        marks = display(db, p, app, item, photos[key])
        if not marks.get("smoke_regions"):
            continue
        archive.append(
            dict(
                frame=key,
                triggered=True,
                origin=key == origin,
                review_only="历史画面，仅供对照",
                observed_at=item["observed_at"],
                summary="同一区域曾报警",
                **marks,
            )
        )
    if not archive:
        return
    evidence["previous_alarms"] = archive
    # Order only a complete, single-camera poll series. Partial or mixed
    # evidence can be viewed individually but must not be labelled first/last.
    entries = archive + [item for item in evidence["items"] if item.get("triggered")]
    if (
        len(entries) != len(alarm_ids)
        or {r.get("frame") for r in entries} != alarm_ids
        or any(not r.get("smoke_regions") or r.get("supplement") for r in entries)
    ):
        return
    try:
        areas = {key: verified_area(db, row, key) for key in alarm_ids}
        chain = {area["track"] for area in areas.values()}
        sequence = sorted(
            entries, key=lambda r: datetime.fromisoformat(r["observed_at"])
        )
    except CHECK_ERRORS + (AttributeError, OverflowError):
        return
    if (
        len(chain) != 1
        or sequence[0]["frame"] != origin
        or any(
            areas[b["frame"]]["previous"] != a["frame"]
            for a, b in zip(sequence, sequence[1:])
        )
        or len({r["observed_at"] for r in entries}) != len(entries)
    ):
        return
    for n, item in enumerate(sequence, 1):
        item["same_camera_order"] = n
    sequence[0]["same_camera_pair"] = sequence[-1]["same_camera_pair"] = True
