"""Rank supplemental smoke checks on registered views, never cancel an alarm.

The caller must meet the scope, digest, capture time, detector and fixed-view
requirements in smoke_sequence. Keep the primary alarm path independent.
A "none" result only means no new prompt. Keep original detections available
for review and continued observation. Agreement is not a fire diagnosis.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timezone
from typing import Literal

from .smoke_sequence import SmokeFrame, _aligned, _review_candidate


@dataclass(frozen=True, slots=True)
class SmokeTriage:
    alarm: bool
    priority: Literal['priority', 'routine', 'none']
    corroborated: bool
    reason: str
    evidence_ids: tuple[str, ...]
    static_repeat: bool = False

    @property
    def needs_followup(self) -> bool:
        """An extra check, distinct from an existing single-frame alarm."""
        return not self.alarm and self.priority != 'none'


def _agreement(frame: SmokeFrame) -> bool:
    return (frame.second_score is not None and frame.second_score >= 0.30
            and frame.box is not None and frame.second_box is not None
            and _aligned(frame.box, frame.second_box, 0.50))


def triage_smoke(current: SmokeFrame, history: Iterable[SmokeFrame] = (), *,
                 threshold: float = 0.5) -> SmokeTriage:
    """Use only prior evidence. Corroboration refers to same-image detector agreement."""
    previous = _review_candidate(current, history, threshold)
    agreed = _agreement(current)
    identity = (current.frame_id,)
    if current.score >= threshold:
        return SmokeTriage(True, 'priority', agreed, '疑似烟雾告警，请立即核实。', identity)
    if previous is None or previous.box is None or current.box is None:
        return SmokeTriage(False, 'none', agreed, '暂无新的补查依据。', identity)

    pair = (previous.frame_id, current.frame_id)
    prior_alarm = previous.score >= threshold
    # JPEG or exposure changes can produce different digests at a static spot.
    # Collapse only weak-to-weak repeats. The first check after a strong alarm
    # stays actionable even if its box is nearly stationary.
    if not prior_alarm and _aligned(previous.box, current.box, 0.90):
        return SmokeTriage(False, 'none', agreed, '疑点位置和范围基本未变，继续观察。', pair,
                           static_repeat=True)

    delta = current.captured_at.astimezone(timezone.utc) - previous.captured_at.astimezone(timezone.utc)
    x1, y1, x2, y2 = current.box
    # A brief burst or a very broad region may be fog. Keep it available for
    # routine follow-up without treating it as urgent based on duration alone.
    if (delta.total_seconds() >= 6 and current.score >= 0.30
            and (x2 - x1) * (y2 - y1) <= 0.06
            and _aligned(previous.box, current.box, 0.40)
            and (prior_alarm or (agreed and _agreement(previous)))):
        reason = ('先前告警位置仍有疑似烟雾，请优先核实。' if prior_alarm
                  else '同一位置多次检出疑似烟雾，两种模型判断一致，请优先核实。')
        return SmokeTriage(False, 'priority', agreed, reason, pair)
    return SmokeTriage(False, 'routine', agreed, '同一位置多次出现疑点，建议补拍核实。', pair)
