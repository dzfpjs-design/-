"""Read and correct a human assessment without accepting or advancing a task."""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException, Response
from pydantic import Field
from sqlalchemy import select

from .contracts import Contract, digest
from .fire_alarm_areas import display
from .fire_neighbor import SAVED, binding
from .industry_automation import IndustryAlarm
from .industry_camera_reports import _photo, references
from .industry_incidents import is_smoke
from .industry_task_models import IndustryTaskRequest
from .map_access import require_evidence
from .models import Audit, uid
from .observation_integrity import CHECK_ERRORS

REVIEW = "industry.fire.neighbor.review"
_STALE = "核对结果已更新，请重新读取。"
_MISSING = "当前警情没有这张可核对的画面。"


class NeighborReview(Contract):
    request_id: UUID
    version: int = Field(strict=True, ge=0)
    label: Literal["smoke", "clear", "uncertain"]


def _saved(p, row):
    return select(Audit).where(
        Audit.workspace_id == p.workspace_id,
        Audit.action == SAVED,
        Audit.object_id.in_(
            select(IndustryAlarm.signal_id).filter_by(
                workspace_id=p.workspace_id, release_id=row.release_id, task_id=row.id
            )
        ),
    )


def revision(db, row, pins):
    """Detect later photos and corrections on an open decision, without making them votes."""
    if not pins:
        return None
    anchors = (
        select(IndustryAlarm.signal_id)
        .filter_by(workspace_id=row.workspace_id, release_id=row.release_id, task_id=row.id)
        .where(IndustryAlarm.signal_id.in_(list(pins)))
    )
    events = list(
        db.execute(
            select(Audit.id, Audit.data["binding"].as_string()).where(
                Audit.workspace_id == row.workspace_id, Audit.action == SAVED, Audit.object_id.in_(anchors)
            )
        )
    )
    if not events:
        return None
    edits = db.execute(
        select(Audit.id, Audit.data["binding"].as_string()).where(
            Audit.workspace_id == row.workspace_id,
            Audit.action == REVIEW,
            Audit.object_id.in_([identity for identity, _ in events]),
        )
    )
    return digest(sorted((identity, key) for identity, key in [*events, *edits]))


def _verified(event):
    value = event.data["value"]
    if event.data["binding"] != binding(event, value):
        raise ValueError("invalid review linkage")
    return value


def _source(db, p, event):
    from .industry_incidents import _frame_audit
    from types import SimpleNamespace

    actor = SimpleNamespace(workspace_id=p.workspace_id, user_id=event.actor_id)
    source = _frame_audit(db, actor, event.object_id, "industry.video.frame")
    value = _verified(event)
    if (
        value["frame"]["anchor"] != event.object_id
        or source["receipt"] != value["frame"]["receipt"]
        or source["alarm_watch"] != value["watch"]
        or source["alarm_areas_key"] != value["source"]
    ):
        raise ValueError("source changed")
    require_evidence(db, p, value["image"])
    return source


def _project(db, p, app, row, event, can_handle):
    value = _verified(event)
    result = dict(
        id=event.id,
        observed_at=value["frame"]["at"],
        kind=value["hit"]["kind"],
        box=value["hit"]["box"],
        label=None,
        version=0,
        can_review=bool(
            can_handle and row.status != "completed" and app["active_release_id"] == row.release_id
        ),
    )
    previous = None
    for vote in db.scalars(
        select(Audit)
        .filter_by(workspace_id=p.workspace_id, object_id=event.id, action=REVIEW)
        .order_by(Audit.data["value"]["version"].as_integer(), Audit.id)
    ):
        record = _verified(vote)
        if (
            record["task"] != row.id
            or record["source"] != event.data["binding"]
            or record["previous"] != previous
            or record["version"] != result["version"] + 1
        ):
            raise ValueError("review version changed")
        previous = vote.data["binding"]
        result.update(label=record["label"], version=record["version"])
    return result, previous


def attach(db, p, app, row, result):
    evidence = result["incident_evidence"]
    anchors = {
        i["frame"]: i.get("camera_name")
        for i in evidence["items"]
        if i.get("smoke_regions")
        and i["triggered"]
        and not i.get("review_only")
        and not i.get("picture_issue")
    }
    if not anchors:
        return
    items = []
    for event in db.scalars(
        _saved(p, row).where(Audit.object_id.in_(list(anchors))).order_by(Audit.created_at, Audit.id)
    ):
        try:
            _source(db, p, event)
            item = _project(db, p, app, row, event, result.get("can_handle"))[0]
            name = anchors[event.object_id]
            if name and name != "同一地块的摄像头":
                item["camera_name"] = name
            items.append(item)
        except CHECK_ERRORS + (AttributeError, OverflowError):
            continue
    if items:
        evidence["neighbor_views"] = items


def access(db, p, app, row, identity, current, body=None):
    from .fire_camera_pairs import _lock_source
    from .industry_incident_evidence import _check

    event = db.scalar(_saved(p, row).filter_by(id=identity))
    if not event or not is_smoke(app, row.business_key):
        raise HTTPException(404, _MISSING)
    try:
        source = _source(db, p, event)
        if body is not None:
            _lock_source(db, p, source)
        _, readings, _ = _check(db, p, app, row)
        item = next(
            (
                i
                for i in readings
                if i["observation_id"] == event.object_id
                and not i.get("review_only")
                and not i.get("picture_issue")
            ),
            None,
        )
        original = references(db, p, row, [item]).get(event.object_id) if item else None
        if not original or not display(db, p, app, item, original):
            raise ValueError("original unavailable")
        value = _verified(event)
        handler = row.status != "completed" and current(app, row)[2]["user_id"] == p.user_id
        result, previous = _project(db, p, app, row, event, handler)
    except CHECK_ERRORS + (AttributeError, OverflowError):
        raise HTTPException(404, _MISSING) from None
    photo, raw = _photo(db, p, value["image"], value["frame"]["sha"])
    if body is None:
        return Response(
            raw,
            media_type=photo.media_type,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'",
            },
        )
    if not result["can_review"]:
        raise HTTPException(403, "请由当前负责人核对疑点。")
    request = str(body.request_id)
    signature = digest([REVIEW, row.id, identity, body.model_dump(mode="json")])
    receipt = db.scalar(
        select(IndustryTaskRequest).filter_by(
            workspace_id=p.workspace_id, app_id=app["id"], request_id=request
        )
    )
    if receipt:
        if receipt.actor_id != p.user_id or receipt.request_hash != signature:
            raise HTTPException(409, _STALE)
        return result
    if body.version != result["version"]:
        raise HTTPException(409, _STALE)
    db.add(
        IndustryTaskRequest(
            workspace_id=p.workspace_id,
            app_id=app["id"],
            task_id=row.id,
            actor_id=p.user_id,
            request_id=request,
            request_hash=signature,
        )
    )
    vote = Audit(id=uid(), workspace_id=p.workspace_id, actor_id=p.user_id, object_id=identity, action=REVIEW)
    record = dict(
        task=row.id,
        source=event.data["binding"],
        previous=previous,
        request=request,
        label=body.label,
        version=body.version + 1,
    )
    vote.data = dict(value=record, binding=binding(vote, record))
    db.add(vote)
    db.commit()
    return dict(result, label=body.label, version=body.version + 1)
