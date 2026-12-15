"""Local smoke review hints for already authorized, fixed-view camera scores.

The caller supplies a bounded history (including the entire lookback window)
and verifies timestamps, image digests, frame registration and access before
calling. Bind scope_id to the workspace, release, monitored object, grant and
detector revisions. The view_id must change with camera pose or crop. Leave it
empty when stationary coverage is unknown. Never treat this hint as a negative
finding, suppression of a prior alert or authorization to control a device.
"""
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
import re


Box = tuple[float, float, float, float]
_MIN_SECONDS = 2
_MAX_SECONDS = 180
_MIN_OVERLAP = 0.25
_WEAK_FLOOR = 0.20


def _unit(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _box(value) -> Box | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4 or not all(map(_unit, value)):
        return None
    x1, y1, x2, y2 = value
    return (x1, y1, x2, y2) if x1 < x2 and y1 < y2 else None


@dataclass(frozen=True, slots=True)
class SmokeFrame:
    """Top detections from a single image, normalized to original xyxy coordinates."""
    scope_id: str
    source_id: str
    view_id: str
    frame_id: str
    captured_at: datetime
    score: float
    box: Box | None = None
    second_score: float | None = None
    second_box: Box | None = None

    def __post_init__(self):
        for identity in (self.scope_id, self.source_id):
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError('Missing observation scope or camera')
        if not isinstance(self.view_id, str):
            raise ValueError('Invalid view identifier')
        if not isinstance(self.frame_id, str) or not re.fullmatch('[0-9a-f]{64}', self.frame_id):
            raise ValueError('Expected the lowercase SHA-256 of the original image')
        if not isinstance(self.captured_at, datetime) or self.captured_at.utcoffset() is None:
            raise ValueError('Capture time must have an explicit timezone')
        if not _unit(self.score):
            raise ValueError('Invalid primary detector score')
        # Missing localization or a damaged optional score only removes
        # corroboration. It must never prevent a primary single-frame alert.
        object.__setattr__(self, 'box', _box(self.box))
        object.__setattr__(self, 'second_box', _box(self.second_box))
        if not _unit(self.second_score):
            object.__setattr__(self, 'second_score', None)


@dataclass(frozen=True, slots=True)
class SmokeAssessment:
    state: Literal['alarm', 'review', 'insufficient']
    reason: str
    evidence_ids: tuple[str, ...]

    @property
    def needs_followup(self) -> bool:
        """Whether weak evidence warrants an extra observation."""
        return self.state == 'review'


def _aligned(a: Box, b: Box, overlap: float = _MIN_OVERLAP) -> bool:
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return False
    intersection = width * height
    union = ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
             - intersection)
    return union > 0 and intersection >= overlap * union


def _supported(frame: SmokeFrame) -> bool:
    return (frame.box is not None and frame.second_box is not None
            and frame.second_score is not None and frame.second_score >= _WEAK_FLOOR
            and _aligned(frame.box, frame.second_box))


def _review_candidate(current: SmokeFrame, history: Iterable[SmokeFrame],
                      threshold: float) -> SmokeFrame | None:
    """Share the exact same admissibility and matching rules with triage."""
    if not _unit(threshold) or not threshold:
        raise ValueError('The configured alert threshold must be in (0, 1]')
    if (current.score >= threshold or current.score < _WEAK_FLOOR
            or current.box is None or not current.view_id.strip()):
        return None

    now = current.captured_at.astimezone(timezone.utc)
    candidates = []
    digests, times = Counter(), Counter()
    for previous in history:
        if (previous.scope_id != current.scope_id or previous.source_id != current.source_id
                or previous.view_id != current.view_id):
            continue
        age = (now - previous.captured_at.astimezone(timezone.utc)).total_seconds()
        if age < 0:
            continue
        if previous.frame_id == current.frame_id:
            return None
        digests[previous.frame_id] += 1
        if _MIN_SECONDS <= age <= _MAX_SECONDS:
            times[age] += 1
            candidates.append((age, previous))

    # Retain only distinct captures. Take the most recent corroboration
    # regardless of queue delivery order.
    for age, previous in sorted(candidates, key=lambda pair: pair[0]):
        if digests[previous.frame_id] != 1 or times[age] != 1:
            continue
        if previous.score < _WEAK_FLOOR or previous.box is None or not _aligned(previous.box, current.box):
            continue
        if previous.score >= threshold or _supported(previous) or _supported(current):
            return previous
    return None


def assess_smoke(current: SmokeFrame, history: Iterable[SmokeFrame] = (), *,
                 threshold: float = 0.5) -> SmokeAssessment:
    """Use prior evidence only. A review never raises the original detector score."""
    previous = _review_candidate(current, history, threshold)
    identity = (current.frame_id,)
    if current.score >= threshold:
        return SmokeAssessment('alarm', '当前影像达到烟雾告警条件。', identity)

    if previous is None:
        return SmokeAssessment('insufficient', '现有影像不足以判断是否有烟雾。', identity)
    evidence = (previous.frame_id, current.frame_id)
    if previous.score >= threshold:
        return SmokeAssessment('review', '先前告警位置仍有疑似烟雾，建议补拍核实。', evidence)
    return SmokeAssessment('review', '同一位置多次出现疑似烟雾，两种模型均有检出，建议补拍。', evidence)
