"""Optional evidence from a later exposure, scoped to one continuous camera read.

A cursor lives only inside its authorized reader. On a restart or gap the pair
must be collected again. Never publish an extra signal or reuse these frames
as training labels.
"""

from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import or_, select

from .contracts import digest
from .evidence import save_evidence
from .fire_alarm_areas import checked as regions, _eligible
from .fire_neighbor_match import consider
from .fire_notice import marker, authorized_frame
from .models import Audit, VideoReadReservation, uid, now
from .services import scoped
from .video_read_boundary import checked

SAVED = "industry.fire.neighbor.saved"
LIMIT = 3


def binding(event, value):
    return digest([event.action, event.id, event.workspace_id, event.actor_id, event.object_id, value])


def _origin(db, p, watch, grant, signal, receipt):
    from .industry_camera_reports import _ACTION
    from .industry_incidents import _frame_audit

    frame = _frame_audit(db, p, signal, "industry.video.frame")
    photo = _frame_audit(db, p, signal, _ACTION)
    if (
        frame["receipt"] != receipt
        or frame["alarm_watch"] != marker(watch, grant)
        or frame.get("picture_issue")
        or frame.get("supplement_task")
        or not frame.get("media_clock")
        or not watch.data.get("continuous")
        or photo["release"] != grant.release_id
        or photo["app"] != grant.app_id
    ):
        return [], None
    return [item["box"] for item in regions(watch, grant, signal, photo, frame)], frame.get("alarm_areas_key")


def _fresh(db, p, hashes):
    from .industry_camera_reports import lock_photos
    from .industry_video_worker import _reported

    if not lock_photos(db, p, hashes, wait=False) or _reported(db, p, hashes):
        return False
    # A new anchor or a new read must not make the same supporting pair fresh.
    # These receipts never prevent independent delivery by the primary detector.
    frames = Audit.data["value"]
    return (
        db.scalar(
            select(Audit.id)
            .where(
                Audit.workspace_id == p.workspace_id,
                Audit.action == SAVED,
                Audit.created_at >= now() - timedelta(days=1),
                or_(
                    frames["frame"]["sha"].as_string().in_(hashes),
                    frames["hit"]["prior"]["sha"].as_string().in_(hashes),
                ),
            )
            .limit(1)
        )
        is None
    )


def _save(db, p, watch, grant, track, frame, hit, raw):
    from .industry_automation import IndustryAlarm
    from .industry_task_models import IndustryTask

    # The same instance lock serializes closure and camera commits. A queued
    # observation can still be routed later, but never append to a closed case.
    closed = (
        select(IndustryTask.id)
        .join(IndustryAlarm, IndustryAlarm.task_id == IndustryTask.id)
        .where(
            IndustryAlarm.workspace_id == p.workspace_id,
            IndustryAlarm.release_id == grant.release_id,
            IndustryAlarm.signal_id == frame["anchor"],
            IndustryTask.status == "completed",
        )
    )
    if db.scalar(closed.limit(1)):
        return False
    receipt = checked(scoped(db, VideoReadReservation, frame["receipt"], p))
    proof = receipt.data["receipt"]["authority"]
    if (
        receipt.actor_id != watch.actor_id
        or receipt.channel_id != watch.channel_id
        or receipt.data["receipt"]["request"]["mode"] != "automatic"
        or not receipt.request_key.startswith("watch:")
    ):
        raise ValueError("camera read changed")
    for sample in [hit["prior"], frame]:
        if not authorized_frame(
            watch,
            grant,
            proof,
            datetime.fromisoformat(sample["at"]),
            receipt,
            dict(segment_batch=sample["serial"], alarm_watch=track["watch"]),
        ):
            raise ValueError("outside authorized read")
    if not _fresh(db, p, [frame["sha"], hit["prior"]["sha"]]):
        return False
    try:
        with db.begin_nested():
            photo = save_evidence(db, p, raw, "image/jpeg")
    except (InterruptedError, BlockingIOError, TimeoutError):
        photo = save_evidence(db, p, raw, "image/jpeg")
    if photo.sha256 != frame["sha"]:
        raise ValueError("photo changed")
    event = Audit(
        id=uid(), workspace_id=p.workspace_id, actor_id=p.user_id, action=SAVED, object_id=frame["anchor"]
    )
    value = dict(image=photo.id, watch=track["watch"], frame=frame, hit=hit, source=track["source"])
    event.data = dict(value=value, binding=binding(event, value))
    db.add(event)
    db.flush()
    return True


def advance(db, p, watch, grant, track, batch, results, serial, signals, sent, previous):
    """Only a single, already saved primary alarm may start a track."""
    tag = marker(watch, grant)
    receipt = watch.data["receipt"]
    if not sent or not sent.get("alarm") or not sent.get("signal"):
        return None
    signal = sent["signal"]
    start = 0
    if signals:
        if len(signals) != 1:
            return None
        index, delivered = next(iter(signals.items()))
        stamp = batch[index][0]
        result = results[index]
        clock = result.get("media_clock") or {}
        if (
            signal != delivered
            or not _eligible(watch, result, stamp)
            or not isinstance(clock.get("pts_us"), int)
        ):
            return None
        occupied, source = _origin(db, p, watch, grant, signal, receipt)
        if not occupied:
            return None
        track = dict(
            watch=tag,
            source=source,
            signal=signal,
            receipt=receipt,
            occupied=occupied,
            count=0,
            cursor=None,
            start=clock,
            at=stamp,
            seen=previous.union(sha256(jpeg).hexdigest() for _, jpeg in batch[: index + 1]),
        )
        start = index + 1
    if not track or (track["watch"], track["signal"], track["receipt"]) != (tag, signal, receipt):
        return None

    # Copy on write so a rolled-back savepoint never consumes a detection.
    track = dict(track, seen=set(track["seen"]), occupied=list(track["occupied"]))
    for i in range(start, len(batch)):
        stamp, raw = batch[i]
        result = results[i]
        clock = result.get("media_clock") or {}
        if (
            stamp <= track["at"]
            or not isinstance(clock.get("pts_us"), int)
            or clock["ordinal"] <= track["start"]["ordinal"]
            or clock["pts_us"] <= track["start"]["pts_us"]
        ):
            return None
        sha = sha256(raw).hexdigest()
        if sha in track["seen"]:
            track["cursor"] = None
            continue
        track["seen"].add(sha)
        if not _eligible(watch, result, stamp):
            track["cursor"] = None
            continue
        cursor, hit = consider(
            track["cursor"],
            anchor=signal,
            primary=track["occupied"][0],
            occupied=track["occupied"],
            result=result,
            threshold=grant.data["threshold"],
            stamp=stamp,
            sha=sha,
            receipt=receipt,
            serial=serial,
            ordinal=clock["ordinal"],
            pts=clock["pts_us"],
        )
        if hit:
            if not _save(db, p, watch, grant, track, cursor["frame"], hit, raw):
                track["cursor"] = None
                continue
            track["occupied"].append(hit["box"])
            track["count"] += 1
            if track["count"] == LIMIT:
                return None
        track["cursor"] = cursor
    return track
