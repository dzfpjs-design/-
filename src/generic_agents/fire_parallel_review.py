"""Optional second opinion for a specific committed, unlabelled camera hint.

Never retain image bytes in the queue. A job can add a magnifier to its own
original only. Neither a new observation nor a task is emitted by this module.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import re
import threading
import time

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .contracts import digest
from .db import engine
from .fire_hint_pair import _verified_original
from .fire_notice import marker
from .fire_watch_focus import compact
from .media_monitor import clock
from .models import Audit, Observation, uid
from .smoke_sequence import _aligned, _unit

_ACTION = "industry.video.hint_location"
logger = logging.getLogger(__name__)


def _pin(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


@dataclass(frozen=True, slots=True)
class Ticket:
    workspace: str
    actor: str
    watch: str
    activation: str
    lease: str
    receipt: str
    batch: int
    signal: str
    revision: str


def _weak(features):
    p, s = features.get("smoke_probability"), features.get("secondary_score")
    if not (_unit(p) and p < .5 and _unit(s)) or features.get("follow_up") is not False:
        return ()
    return tuple(b for key, score, floor in (("box", p, .2), ("secondary_box", s, .5))
                 if score >= floor and (b := compact(features.get(key))))


def _origin(frame):
    return frame.data.get("pair_source", frame.data.get("opening_source"))


def _eligible(frame, grant, watch):
    data = frame.data
    return (grant.data["threshold"] == .5 and frame.label is None and not frame.task_id
            and type(_origin(frame)) is dict and data.get("hint")
            and not any(k in data for k in ("temporal", "region", "focus", "review_cue"))
            and _origin(frame).get("watch") == marker(watch, grant)
            and not data.get("learned") and bool(_weak(data["features"])))


def _match(frame, box):
    box = compact(box)
    if box and any(_aligned(box, weak, .50) for weak in _weak(frame.data["features"])):
        return box
    return None


def _binding(frame, revision, box):
    return digest(["camera-location-v1", frame.workspace_id, frame.id, frame.signal, frame.data["hint"],
                   _origin(frame), frame.data["sha"], revision, box])


def magnifier(db, p, watch, grant, frame):
    """An optional display suggestion, never a preselected human label."""
    try:
        note = frame.data.get("local_location")
        if not note or not p or p.workspace_id != frame.workspace_id or not _eligible(frame, grant, watch):
            return None
        if frame.workspace_id != watch.workspace_id or grant.id != watch.grant_id:
            return None
        box = _match(frame, note["box"])
        if not box or not _pin(note["revision"]):
            return None
        audit = db.scalar(select(Audit).filter_by(id=note["audit"], workspace_id=p.workspace_id,
                           actor_id=watch.actor_id, action=_ACTION, object_id=frame.signal))
        if audit is None or audit.data != {"binding": _binding(frame, note["revision"], box),
                                           "revision": note["revision"]}:
            return None
        if _verified_original(db, p, watch, grant, frame, still=True):
            return box
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
        pass
    return None


def _current(db, job, pins, node, *, commit):
    from .fire_review import FireFrame, _scope
    from .industry_video_worker import _authorized_read, _Authority
    actor = _Authority(job.workspace, job.actor)
    watch, grant, _, _, _ = _authorized_read(db, actor, job.watch, job.lease, job.receipt, node)
    if (marker(watch, grant) != job.activation or tuple(watch.data["models"]) != pins
            or not watch.data.get("continuous") or watch.data.get("segment_batch", 0) < job.batch
            or not watch.data.get("stream_until") or clock(db).timestamp() >= watch.data["stream_until"]):
        return None
    stmt = select(FireFrame).filter_by(workspace_id=job.workspace, scope=_scope(watch),
                                       signal=job.signal)
    frame = db.scalar(stmt.with_for_update() if commit else stmt)
    if not frame or not _eligible(frame, grant, watch) or "local_location" in frame.data:
        return None
    origin = _origin(frame)
    if origin["receipt"] != job.receipt or origin["batch"] != job.batch:
        return None
    verified = _verified_original(db, actor, watch, grant, frame, still=True)
    if not verified or clock(db).timestamp() >= watch.data["stream_until"]:
        return None
    return actor, watch, frame, verified[1] if not commit else None


def _ready(job):
    """The photo and its processing receipt commit in separate transactions."""
    from .industry_video import IndustryVideoWatch as Watch
    limit = time.monotonic() + 5
    wait = .05
    while True:
        with Session(engine()) as db:
            status = db.scalar(select(Observation.status).join(Watch, Watch.workspace_id == Observation.workspace_id)
                               .where(Observation.id == job.signal, Observation.workspace_id == job.workspace,
                                      Watch.id == job.watch, Watch.enabled.is_(True), Watch.actor_id == job.actor,
                                      Watch.data["receipt"].as_string() == job.receipt,
                                      Watch.data["lease"].as_string() == job.lease))
        if status == "processed":
            return True
        if not status or time.monotonic() >= limit:
            return False
        time.sleep(wait)
        wait = min(.5, 2*wait)


def _run(job, pins, node, localize):
    if not _ready(job):
        return "expired"
    with Session(engine()) as db, db.begin():
        active = _current(db, job, pins, node, commit=False)
        if active is None:
            return "expired"
        _, _, frame, photo = active
        binding = _binding(frame, job.revision, None)
        del active
    # No transaction, worker lease lock or camera connection during inference.
    box = localize(photo)
    del photo
    if box is None:
        return "no_match"
    if compact(box) is None:
        return "invalid"
    with Session(engine()) as db, db.begin():
        active = _current(db, job, pins, node, commit=True)
        if active is None:
            return "expired"
        actor, _, frame, _ = active
        if binding != _binding(frame, job.revision, None):
            return "expired"
        location = _match(frame, box)
        if location is None:
            return "no_match"
        audit_id = uid()
        db.add(Audit(id=audit_id, workspace_id=job.workspace, actor_id=actor.user_id,
                     action=_ACTION, object_id=job.signal,
                     data=dict(revision=job.revision, binding=_binding(frame, job.revision, location))))
        frame.data = {**frame.data, "local_location": dict(
            audit=audit_id, box=location, revision=job.revision)}
    return "saved"


class ReviewLane:
    """Explicitly supplied by the reader, scoped to one workspace and model pair."""

    def __init__(self, workspace, pins, revision, localize, *, node=None):
        if (not workspace or not _pin(revision) or len(pins) != 2 or pins[0] == pins[1]
                or not all(_pin(p) for p in pins) or not callable(localize)):
            raise ValueError("Invalid review source")
        self.workspace, self.pins, self.revision = workspace, tuple(pins), revision
        self._localize, self._node = localize, node
        self._jobs = {}
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="camera-review")

    def offer(self, watch, grant, batch, results):
        latest = watch.data.get("latest") or {}
        if (watch.workspace_id != self.workspace or grant.workspace_id != self.workspace
                or watch.grant_id != grant.id or not watch.enabled or not watch.data.get("continuous")
                or not watch.data.get("lease") or not watch.data.get("receipt")
                or tuple(watch.data["models"]) != self.pins or grant.data.get("threshold") != .5
                or watch.data.get("signal_outage") or latest.get("alarm") is not False
                or latest.get("category") != "weak"
                or not latest.get("signal")):
            return None
        from .fire_visibility import picture_issue
        from .fire_watch_focus import location, review_cue
        from .fire_sampling import hide_suggestions
        for (stamp, _), result in zip(batch, results, strict=True):
            if stamp.isoformat() != latest["at"]:
                continue
            if (result.get("alarm") is not False or result.get("category") != "weak"
                    or result.get("visibility") != "detail" or picture_issue(result)
                    or result.get("observation_issue") not in (None, "single_frame")
                    or any(result.get(k) for k in ("learned", "temporal_review", "signal_missing",
                                                   "view_changed", "comparison_failed", "adjacent"))
                    or not result.get("media_clock") or not _weak(result)
                    or location(result, .5) or review_cue(dict(result, threshold=.5))
                    or hide_suggestions(watch, stamp)):
                return None
            job = Ticket(self.workspace, watch.actor_id, watch.id, marker(watch, grant), watch.data["lease"],
                         watch.data["receipt"], watch.data["segment_batch"], latest["signal"], self.revision)
            return self._submit(job)
        return None

    def _submit(self, job):
        with self._lock:
            if job in self._jobs:
                previous = self._jobs[job]
                if not previous.done():
                    return previous
                del self._jobs[job]
            if len(self._jobs) >= 2:
                return None
            future = self._pool.submit(self._process, job)
            self._jobs[job] = future
            future.add_done_callback(lambda f: self._release(job, f))
            return future

    def _process(self, job):
        if job.workspace != self.workspace or job.revision != self.revision:
            return "expired"
        try:
            return _run(job, self.pins, self._node, self._localize)
        except HTTPException:
            return "expired"
        except Exception as exc:
            logger.warning("Camera hint unavailable (%s)", type(exc).__name__)
            return "unavailable"

    def _release(self, job, future):
        with self._lock:
            if self._jobs.get(job) is future:
                self._jobs.pop(job)

    def close(self):
        self._pool.shutdown(wait=True, cancel_futures=True)
