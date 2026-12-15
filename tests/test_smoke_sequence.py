from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from generic_agents.smoke_sequence import SmokeFrame, assess_smoke


NOW = datetime(2026, 4, 12, 8, tzinfo=timezone.utc)
BOX = (0.3, 0.45, 0.35, 0.49)
OTHER = (0.05, 0.12, 0.11, 0.17)


def frame(name='current', age=0, score=0.35, **kwargs):
    base = SmokeFrame('release-grant-v1', 'fixed-camera', 'west', sha256(name.encode()).hexdigest(),
                      NOW - timedelta(seconds=age), score, BOX)
    return replace(base, **kwargs)


def test_high_score_does_not_wait_for_history_or_secondary_verification():
    def unavailable():
        raise AssertionError('A single-frame alarm cannot wait for historic frames')
        yield

    result = assess_smoke(frame(score=0.5, view_id='', box=None), unavailable())
    assert result.state == 'alarm' and result.evidence_ids == (frame().frame_id,)
    assert not result.needs_followup
    assert assess_smoke(frame(score=0.18), threshold=0.18).state == 'alarm'


def test_same_frame_models_are_not_two_points_in_time():
    current = frame(second_score=0.95, second_box=BOX)
    assert assess_smoke(current).state == 'insufficient'
    assert assess_smoke(current, [frame(age=25)]).state == 'insufficient'
    # A single view of the same frame cannot be counted twice under a different timestamp.
    assert assess_smoke(current, [frame(age=3), frame('other', age=8)]).state == 'insufficient'


def test_aligned_repeated_signal_requests_review_but_does_not_raise_a_new_alarm():
    prior = frame('before', age=40, second_score=0.21, second_box=BOX)
    current = frame(box=(0.31, 0.45, 0.36, 0.49))
    result = assess_smoke(current, [prior])
    assert result.state == 'review' and result.needs_followup
    assert result.evidence_ids == (prior.frame_id, current.frame_id)
    assert assess_smoke(current, [replace(prior, second_box=OTHER)]).state == 'insufficient'
    assert assess_smoke(current, [replace(prior, second_score=None)]).state == 'insufficient'
    assert assess_smoke(current, [replace(prior, score=0.1)]).state == 'insufficient'
    # A still-visible region after a preceding alarm deserves a second look.
    assert assess_smoke(current, [frame('before', age=30, score=0.65)]).state == 'review'


@pytest.mark.parametrize('changes', [
    {'scope_id': 'release-grant-v2'}, {'source_id': 'same-site-backup'}, {'view_id': 'east'},
    {'view_id': ''}, {'box': None}, {'box': OTHER}, {'box': (0.3, 0.5, 0.3, 0.6)},
    {'box': (-0.1, 0.3, 0.4, 0.8)}, {'box': (0.3, 0.3, float('nan'), 0.5)},
    {'box': (0.25, 0.25, 0.6, 0.8)}
])
def test_cross_scope_view_or_location_does_not_corroborate(changes):
    previous = frame('previous', age=40, score=0.8, **changes)
    result = assess_smoke(frame(), [previous])
    assert result.state == 'insufficient' and not result.needs_followup
    assert previous.frame_id not in result.evidence_ids


@pytest.mark.parametrize('age, expected', [
    (-10, False), (0, False), (1.999, False), (2, True), (180, True), (180.001, False)
])
def test_causal_utc_window_includes_boundaries_only(age, expected):
    previous = frame('other', age, 0.8)
    stamp = previous.captured_at.astimezone(timezone(timedelta(hours=8)))
    assert assess_smoke(frame(), [replace(previous, captured_at=stamp)]).needs_followup is expected


def test_no_replay_no_reordering_and_no_ambiguous_timestamps():
    previous = frame('a', 20, 0.65)
    older = frame('b', 90, 0.72)
    assert assess_smoke(frame(), [older, previous]) == assess_smoke(frame(), [previous, older])
    assert assess_smoke(frame(), [older, previous]).evidence_ids[0] == previous.frame_id
    assert not assess_smoke(frame(), [older, frame('b', 300, 0.72)]).needs_followup
    assert not assess_smoke(frame(), [previous, frame('other', 20)]).needs_followup
    assert not assess_smoke(frame(view_id=''), [previous]).needs_followup
    assert not assess_smoke(frame(score=0.19), [previous]).needs_followup


@pytest.mark.parametrize('bad', [float('inf'), float('nan'), -0.1, 1.1, True, '0.75', None])
def test_reject_unsupported_threshold_and_primary_score(bad):
    with pytest.raises(ValueError):
        assess_smoke(frame(), threshold=bad)
    with pytest.raises(ValueError):
        frame(score=bad)


def test_timestamps_content_keys_and_identifiers_must_be_explicit():
    for change in ({'scope_id': ' '}, {'source_id': ''}, {'frame_id':'fake'},
                   {'captured_at': NOW.replace(tzinfo=None)}):
        with pytest.raises(ValueError):
            frame(**change)
    with pytest.raises(ValueError):
        assess_smoke(frame(), threshold=0)
