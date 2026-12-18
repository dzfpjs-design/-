"""Watch overlays and evidence integrity with no database, images or detectors."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from generic_agents import fire_hints as hints, fire_sampling, fire_watch_focus as focus
from generic_agents.contracts import digest

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)
BOX = [.25, .25, .5, .5]
OTHER = [.6, .6, .75, .75]
WEAK = dict(category='weak', alarm=False, follow_up=False, visibility='detail',
            secondary_score=.5, secondary_box=BOX)


def watch(**changes):
    return SimpleNamespace(id='camera', data={'activation': 'first', **changes})


def frame(seconds=0, sha='a', threshold=.5):
    return SimpleNamespace(workspace_id='forest', scope='north', signal='signal', task_id=None,
        observed=NOW+timedelta(seconds=seconds), label=None,
        data=dict(photo='photo', sha=sha*64, features=dict(threshold=threshold),
                  learned=False, model_revision=None))


def test_auxiliary_floor_authorization_and_invalid_geometry():
    assert focus.auxiliary(.5, BOX, .3) == focus.auxiliary(.5, BOX, .5) == BOX
    assert focus.auxiliary(.75, BOX, .75) == BOX
    for score, threshold in ((.499, .3), (.749, .75), (.9, 0), (True, .5), (1.1, .5), (.9, None)):
        assert focus.auxiliary(score, BOX, threshold) is None
    for box in (None, 'abcd', [0, 0, 1], [0, 0, .5, .3], [0, 0, 1, 1], [.1, 0, .1, .2],
                [False, 0, .1, .1], [0, 0, float('nan'), .1], [0, 0, 1.1, .05]):
        assert focus.auxiliary(.95, box, .5) is None


def test_visible_location_protects_existing_review_and_excludes_degraded_frames():
    assert focus.location(WEAK, .5) == BOX
    assert focus.location(WEAK, .5, dict(box=OTHER)) == OTHER
    for flag in ('alarm', 'follow_up'):
        assert focus.location(dict(WEAK, **{flag: True}, follow_up_box=OTHER), .5, dict(box=BOX)) == OTHER
    for change in (dict(visibility='unknown'), dict(signal_missing=True), dict(observation_issue='stale'),
                   dict(observation_issue='frozen'), dict(observation_issue='low_detail')):
        bad = dict(WEAK, **change)
        assert focus.location(bad, .5) is None
        assert focus.location(bad, .5, dict(box=OTHER)) is None


def test_only_autonomous_unassigned_hints_get_a_watch_location():
    for row, task, extra, result in ((watch(requested=True), None, None, WEAK),
                                     (watch(), 'task', None, WEAK),
                                     (watch(), None, dict(task_id='task'), WEAK),
                                     (watch(), None, None, dict(WEAK, alarm=True))):
        f = frame()
        f.task_id = task
        hints.mark(f, row, result, extra)
        assert 'hint' not in f.data and 'focus' not in f.data
    for row, result in ((watch(activation=None), WEAK), (watch(), dict(WEAK, learned=True)),
                        (watch(), dict(WEAK, follow_up=True))):
        f = frame()
        hints.mark(f, row, result, None)
        assert 'hint' in f.data and 'focus' not in f.data
    f = frame(threshold=.75)
    hints.mark(f, watch(), WEAK, None)
    assert 'focus' not in f.data


def test_blind_sampling_until_exclusive_and_malformed_policy_hides_overlay():
    assert not fire_sampling.hide_suggestions(watch(), NOW)
    for policy, hidden in ((dict(until=(NOW+timedelta(microseconds=1)).isoformat()), True),
                           (dict(until=NOW.isoformat()), False), (dict(until='bad'), True),
                           (dict(until=NOW.replace(tzinfo=None).isoformat()), True), (dict(since='old'), True)):
        row, f = watch(sampling=policy), frame()
        assert fire_sampling.hide_suggestions(row, NOW) is hidden
        hints.mark(f, row, WEAK, None)
        assert ('focus' not in f.data) is hidden
        hints.validate(f)


def test_legacy_digests_and_temporal_evidence_are_unchanged():
    for temporal in (None, dict(box=OTHER)):
        f = frame()
        old = ['forest', 'north', 'signal', NOW.timestamp(), 'photo', 'a'*64, {'threshold': .5}, None, False]
        if temporal:
            f.data['temporal'] = temporal
            old.append(temporal)
            hints.mark(f, watch(), WEAK, None)
            assert 'focus' not in f.data
            assert f.data['hint'] == digest(old)
        f.data['hint'] = digest(old)
        hints.validate(f)
        f.data['focus'] = dict(box=BOX, watch='injected')
        with pytest.raises(HTTPException) as exc:
            hints.validate(f)
        assert exc.value.status_code == 409


def test_new_digest_binds_both_location_and_watch():
    for change in (dict(box=OTHER), dict(watch='changed')):
        f = frame()
        hints.mark(f, watch(), WEAK, None)
        assert f.data['focus'] == dict(box=BOX, watch=digest(['camera', 'first']))
        hints.validate(f)
        f.data['focus'].update(change)
        assert f.data['hint'] != hints._integrity(f)
        with pytest.raises(HTTPException) as exc:
            hints.validate(f)
        assert exc.value.status_code == 409


def test_single_photo_focus_is_available_only_during_same_pending_review():
    f = frame()
    f.data['features'].update(secondary_score=.5, secondary_box=BOX, follow_up=False)
    hints.mark(f, watch(), WEAK, None)
    assert hints._magnifier(f, watch()) == BOX
    assert hints._magnifier(f, watch(activation='other')) is None
    assert hints._magnifier(f, watch(sampling=dict(until=(NOW+timedelta(seconds=90)).isoformat()))) is None
    f.label = 'smoke'
    assert hints._magnifier(f, watch()) is None
    f.label = None
    for key in ('review_cue','region','temporal'):
        f.data[key] = {}
        f.data['hint'] = hints._integrity(f)
        assert hints._magnifier(f, watch()) is None
        del f.data[key]
    f.data['hint'] = hints._integrity(f)
    f.data['focus']['box'] = OTHER
    assert hints._magnifier(f, watch()) is None
    f.data['hint'] = hints._integrity(f)
    assert hints._magnifier(f, watch()) is None
    for key in ('view_changed','comparison_failed','signal_missing'):
        bad = frame()
        hints.mark(bad, watch(), dict(WEAK, **{key:True}), None)
        assert 'focus' not in bad.data


def test_compare_only_distinct_pending_photos_within_same_watch_and_interval():
    def marked(seconds, sha='b', activation='first', box=BOX):
        f = frame(seconds, sha)
        hints.mark(f, watch(activation=activation), dict(WEAK, secondary_box=box), None)
        return f
    old = marked(0, 'a')
    for gap in (2, 1800):
        assert focus.comparable(marked(gap, box=[.25, .25, .375, .5]), old)  # IoU exactly .5
    for bad in (None, frame(3), marked(-3), marked(1.999), marked(1800.001), marked(5, 'a'),
                marked(5, activation='next'), marked(5, box=OTHER), marked(5, box=[.25, .25, .374, .5])):
        assert not focus.comparable(bad, old)
    for attr in ('scope', 'workspace_id', 'label'):
        new = marked(5)
        setattr(new, attr, 'other')
        assert not focus.comparable(new, old)
