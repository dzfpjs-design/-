"""Synthetic predictions and clocks only. No media, model weights or service."""
from pathlib import Path

import pytest

from scripts import fire_semantic_probe as probe
from scripts import fire_semantic_score as score
from scripts.fire_semantic_inputs import digest, store


BOX = [.25, .25, .75, .75]


def view(smoke=1., other=-1.):
    return [smoke] * len(probe.SMOKE) + [other] * len(probe.ALTERNATIVES)


def test_both_views_must_beat_the_absolute_and_relative_cutoffs():
    assert score.evidence([view(), view(2., 1.5)], True) == dict(positive=True, absolute=1., margin=.5)
    for weak in (view(0.), view(2., 2.), view(3., 4.)):
        assert not score.evidence([view(), weak], True)['positive']
        assert not score.evidence([weak, view()], True)['positive']


@pytest.mark.parametrize('views,crop', [
    ([view()], True), ([view(), view()], False), ([view()[:-1]], False),
    ([view(float('nan'))], False), ([view(other=float('inf'))], False), ([view(True)], False),
])
def test_missing_extra_or_malformed_evidence_is_not_negative_evidence(views, crop):
    with pytest.raises(ValueError):
        score.evidence(views, crop)


@pytest.mark.parametrize('change', ['ok', 'bytes', 'policy', 'foreign', 'order', 'missing', 'timing'])
def test_frozen_request_prediction_bindings(tmp_path, change):
    folder = tmp_path/'scores'
    folder.mkdir()
    requests = {'b': dict(crop=BOX), 'a': dict(crop=None)}
    plan = dict(model=probe.MODEL, revision=probe.REVISION, files=probe.FILES,
                input=probe.INPUT, policy=probe.RULES.copy(), prompts=probe.SMOKE + probe.ALTERNATIVES,
                block=probe.BLOCK, code=digest(Path(probe.__file__).read_bytes()),
                device='cpu', versions=['synthetic'], batch=2)
    if change == 'policy':
        plan['policy']['weak'] = .01
    pin = store(folder/'plan.json', plan)
    rows = [dict(key='a', logits=[view()]), dict(key='b', logits=[view(), view(-1.)])]
    if change == 'order':
        rows.reverse()
    block = dict(plan='other' if change == 'foreign' else pin, rows=rows, read_ms=1.,
                 infer_ms=-1. if change == 'timing' else 2.)
    path = folder/'00000.json'
    files = {path.name: store(path, block)}
    seal = store(folder/'index.json', dict(plan=pin, files={} if change == 'missing' else files))
    if change == 'bytes':
        path.write_bytes(path.read_bytes()+b' ')
    if change != 'ok':
        with pytest.raises(ValueError):
            score.predictions(tmp_path, requests, seal)
        return
    scored, info = score.predictions(tmp_path, requests, seal)
    assert scored['a']['positive'] and not scored['b']['positive']
    assert (info['requests'], info['crops'], info['seal']) == (2, 1, seal)


def decision(primary=.0, secondary=.0, temporal=False, positive=False):
    return score.decide(dict(primary=primary, secondary=secondary, temporal=temporal),
                        dict(positive=positive))


def test_context_can_supplement_but_never_veto_an_existing_prompt():
    assert all(decision(.5, temporal=True).values())
    assert decision(temporal=True)['temporal_plus']
    assert not any(decision(.199, .499, positive=True).values())
    for flags in (decision(.2, positive=True), decision(secondary=.5, positive=True)):
        assert flags == dict(primary=False, temporal=False, primary_plus=True, temporal_plus=True)
    with pytest.raises(ValueError, match='temporal'):
        decision(.5, temporal=False)


def replay(at, prior=None, crop=BOX, late=None, bad_clock=False, left_mark=False):
    human = dict(group_first=10, group_last=130, L=10, R=70)
    stamps = [10, 40, 70, 130, 131]
    rows = [dict(stamp=t, onset=t-70, before=t-10, split='val') for t in stamps]
    if bad_clock:
        rows[1]['before'] += 1
    flags = [decision(.5, temporal=True) if t in (prior, late) else decision() for t in stamps]
    flags[2] = at
    meta = dict(human=human, refs=[BOX], temporal=[0., 0., .1, .1], left_refs=[BOX] if left_mark else [])
    return score.endpoint(rows, flags, meta, crop)['methods']


def test_short_window_does_not_erase_conflicting_left_box_or_earlier_hint():
    hit = decision(.2, positive=True)
    assert replay(hit)['primary_plus']['clear_left_short_iou50']
    conflict = replay(hit, left_mark=True)['primary_plus']
    assert conflict['short_clean_iou50'] and not conflict['clear_left_short_iou50']
    assert not replay(hit, prior=10)['primary_plus']['short_clean_iou50']


def test_workload_sorts_exposures_and_merges_only_adjacent_hints_within_five_minutes():
    rows = [dict(stamp=t) for t in (301, 1, 602, 500)]
    flags = [dict(primary=f, primary_plus=True) for f in (True,True,True,False)]
    assert score.control(rows, flags)['periods'] == dict(primary=2, primary_plus=1)
    with pytest.raises(ValueError, match='Repeated'):
        score.control(rows+[rows[0]],flags+[flags[0]])


def test_recheck_cannot_relocate_existing_temporal_prompt_or_invent_a_region():
    flags = decision(.2, temporal=True, positive=True)
    at = replay(flags, crop=[.25, .25, .5, .75])
    assert at['primary_plus']['clean_iou50']  # exactly .50
    assert not at['temporal_plus']['at_r_iou50']
    unlocated = replay(decision(secondary=.5, positive=True), crop=None)['primary_plus']
    assert unlocated['at_r_no_box'] and unlocated['clean_at_r'] and not unlocated['clean_iou50']


def test_no_credit_for_premature_prompts_or_broken_clocks():
    hit = decision(.2, positive=True)
    for prior in (10, 40):
        result = replay(hit, prior=prior)['primary_plus']
        assert result['at_r_iou50'] and result['by_r60'] and result['prior']
        assert result['prior_clear'] == (prior == 10)
        assert not any(result[k] for k in ('clean_r60', 'clean_at_r', 'clean_iou50'))
    assert replay(decision(), late=130)['primary']['clean_r60']
    assert not replay(decision(), late=131)['primary']['by_r60']
    with pytest.raises(ValueError, match='clock'):
        replay(hit, bad_clock=True)


def test_equal_scores_share_auc_credit_and_all_cutoff_ties_are_counted():
    result = score.ranking([1.] * 49 + [.5], [.5, .5, .0])
    assert result['auc'] == pytest.approx(149/150)
    assert (result['selected'], result['selected_positive']) == (52, 50)
    with pytest.raises(ValueError, match='Missing comparison'):
        score.ranking([], [1.])


def test_crop_includes_detector_at_the_boundary_and_stays_inside_the_frame():
    assert probe.crop_rect([.95, .9, 1., 1.], 200, 100) == (175, 75, 200, 100)
    assert probe.crop_rect([0., 0., .9, .7], 200, 100) == (0, 0, 200, 100)
    with pytest.raises(ValueError, match='proposal'):
        probe.crop_rect([.2, .4, .1, .8], 200, 100)
