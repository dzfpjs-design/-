from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from generic_agents.smoke_sequence import SmokeFrame, assess_smoke
from generic_agents.smoke_triage import triage_smoke


NOW = datetime(2026, 9, 1, tzinfo=timezone.utc)
HERE = (0.50, 0.25, 0.60, 0.35)
BEFORE = (0.48, 0.24, 0.58, 0.34)
FAR = (0.11, 0.12, 0.21, 0.22)


def detection(name='current', seconds=0, box=HERE, **changes):
    frame = SmokeFrame('authorized', 'camera', 'north', sha256(name.encode()).hexdigest(),
                       NOW - timedelta(seconds=seconds), 0.42, box, 0.38, box)
    return replace(frame, **changes)


@pytest.mark.parametrize('limit', [0.1, 0.5, 1.0])
def test_primary_alert_preserved_without_reading_history_or_waiting_for_corroboration(limit):
    def offline():
        raise AssertionError('Do not hold up a primary alarm')
        yield
    frame = detection(score=limit, box=None, view_id='', second_score=float('nan'))
    result = triage_smoke(frame, offline(), threshold=limit)
    assert result.alarm and result.priority == 'priority'
    assert not result.needs_followup and not result.corroborated
    assert result.evidence_ids == (frame.frame_id,)


@pytest.mark.parametrize('limit', [0, -0.1, 2, float('nan'), True])
def test_invalid_threshold_not_accepted(limit):
    with pytest.raises(ValueError):
        triage_smoke(detection(), threshold=limit)


def test_static_repeat_may_include_first_prompt_and_cannot_cancel_an_alarm():
    current = detection()
    previous = detection('earlier', 30)
    assert not assess_smoke(previous).needs_followup
    assert assess_smoke(current, [previous]).needs_followup
    result = triage_smoke(current, [previous])
    assert result.static_repeat and not result.alarm
    assert result.priority == 'none' and result.corroborated
    assert result.evidence_ids == (previous.frame_id, current.frame_id)
    assert triage_smoke(replace(current, score=0.65), [previous]).alarm
    prior_alarm = replace(previous, score=0.5, second_score=None)
    still_active = triage_smoke(current, [prior_alarm])
    assert still_active.priority == 'priority' and not still_active.static_repeat
    assert still_active.needs_followup and not still_active.alarm


@pytest.mark.parametrize('seconds,priority', [(1, 'none'), (2, 'routine'), (5.99, 'routine'),
                                              (6, 'priority'), (180, 'priority'), (181, 'none')])
def test_eligible_time_is_based_on_capture_not_delivery(seconds, priority):
    previous = detection('prior', seconds, BEFORE)
    result = triage_smoke(detection(), iter([previous]))
    assert not result.alarm and result.priority == priority
    assert result.needs_followup is (priority != 'none')


@pytest.mark.parametrize('changes', [
    {'source_id': 'another'}, {'scope_id': 'revoked'}, {'view_id': 'other'},
    {'box': FAR}, {'captured_at': NOW + timedelta(seconds=1)},
])
def test_ineligible_history_cannot_change_decision(changes):
    current = detection()
    prior = detection('prior', 20, BEFORE)
    rejected = replace(prior, **changes)
    result = triage_smoke(current, [rejected])
    assert result.priority == 'none' and result.evidence_ids == (current.frame_id,)
    # A matching digest belonging to the wrong scope cannot provide coordinates.
    if changes.keys() != {'box'}:
        assert triage_smoke(current, [rejected, prior]) == triage_smoke(current, [prior])


def test_duplicate_observations_and_replays_are_not_confirmations():
    current = detection()
    prior = detection('prior', 20, BEFORE)
    for history in ([prior, prior], [prior, detection('another', 20, BEFORE)],
                    [prior, replace(current, captured_at=NOW - timedelta(seconds=4))]):
        result = triage_smoke(current, history)
        assert not result.needs_followup and not result.static_repeat


@pytest.mark.parametrize('changes', [
    {'second_score': None}, {'second_score': 0.29}, {'second_box': FAR}, {'score': 0.29},
])
def test_limited_support_keeps_routine_check(changes):
    current = detection(**changes)
    previous = detection('earlier', 22, BEFORE)
    assert triage_smoke(current, [previous]).priority == 'routine'


def test_broad_or_short_lived_shapes_do_not_gain_urgency_by_agreement_alone():
    current = detection(box=(0.1, 0.1, 0.8, 0.6))
    previous = detection('prior', 15, (0.2, 0.1, 0.9, 0.6))
    assert triage_smoke(current, [previous]).priority == 'routine'
    assert triage_smoke(detection(), [detection('prior', 12, BEFORE)]).corroborated
    assert not triage_smoke(detection(second_box=FAR), [previous]).corroborated
