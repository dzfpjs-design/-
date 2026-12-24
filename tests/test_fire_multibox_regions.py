"""Synthetic geometry only. No archive, detector weights, camera or database."""
from copy import deepcopy
from math import inf, nan

import pytest

pytest.importorskip('numpy')
pytest.importorskip('cv2')
from scripts import fire_multibox_regions as regions


SIZE = (1024, 512)
LEFT = (.125, .25, .1875, .3125)
RIGHT = (.625, .25, .6875, .3125)


def move(box, x=0., y=0.):
    a, b, c, d = box
    return a+x, b+y, c+x, d+y


def mark(box, score=.8):
    return dict(box=box, score=score)


def views():
    return [[dict(peak=(.01, None), proposals=[]) for _ in range(3)] for _ in range(5)]


def head(*items):
    return dict(peak=items[0], proposals=[mark(box, score) for score, box in items])


def pairs(data, *, strong=False):
    return regions.candidates(regions.proposals(data, top=False), strong=strong)


def test_one_detector_cannot_confirm_itself_even_in_all_five_views():
    data = views()
    for tile in data:
        tile[0] = head((.9, LEFT))
    assert not pairs(data)
    data[1][2] = head((.6, LEFT))
    additions = regions.pick([], pairs(data), SIZE)
    assert len(additions) == 1
    assert {m for _, m, _ in additions[0]['witnesses']} == {0, 2}


@pytest.mark.parametrize('peak,other,normal,strong', [
    (.2, .05, True, False), (.5, .2, True, True),
    (.499, .2, True, False), (.8, .199, True, False), (.19, .19, False, False),
])
def test_each_arm_requires_two_scores_even_when_weaker_detection_is_first(peak,other,normal,strong):
    data = views()
    data[0][0] = head((other, LEFT))
    data[1][1] = head((peak, LEFT))
    assert bool(pairs(data)) is normal
    assert bool(pairs(data, strong=True)) is strong


def test_nonlocal_and_barely_overlapping_candidates_do_not_confirm():
    data = views()
    broad = (0., 0., .5, .5)
    data[0][0] = head((.96, broad), (.91, LEFT))
    data[0][1] = head((.95, broad), (.90, move(LEFT, x=3/64)))
    assert not pairs(data)


def test_full_proposals_recover_secondary_without_changing_the_primary_or_peak_control():
    data = views()
    for model in (0, 1):
        data[0][model] = head((.93, LEFT), (.68, RIGHT))
    fixed = [mark(LEFT,.93)]
    original = deepcopy((fixed, data))
    decisions = regions.decide(fixed, data, SIZE)
    assert (fixed, data) == original
    assert decisions['primary'] == fixed
    for name, selected in decisions.items():
        assert selected[:1] == fixed
        if name.startswith('peak_'):
            assert selected == fixed
        elif name.startswith('all_'):
            assert selected[1:] == [dict(box=RIGHT, score=.68, witnesses=[(0,0,1),(0,1,1)])]


def test_letterbox_peak_never_promotes_next_box_into_top_only_comparison():
    data = views()
    data[0][0] = dict(peak=(.9, None), proposals=[mark(RIGHT)])
    data[0][1] = head((.77, RIGHT))
    result = regions.decide([], data, SIZE)
    assert result['peak_wide'] == []
    assert [v['box'] for v in result['all_wide']] == [RIGHT]


def test_gap_is_four_percent_in_wide_arm_and_quarter_of_smaller_span_in_close_arm():
    smaller = (.19921875, .25, .23046875, .3125)
    for a,b in ((smaller, LEFT),(LEFT,smaller)):
        assert not regions.separated(a,b,SIZE,False)
        assert regions.separated(a,b,SIZE,True)
    assert regions.separated(LEFT, move(LEFT, x=.0625+.04), SIZE, False)
    assert not regions.separated(LEFT, move(LEFT, x=.0625+.039), SIZE, False)
    assert regions.separated(LEFT, move(LEFT, x=.0625+.015625), SIZE, True)
    assert not regions.separated(LEFT, move(LEFT, x=.0625+.015), SIZE, True)
    assert not regions.separated(LEFT, move(LEFT, x=.0625), SIZE, True)


@pytest.mark.parametrize('axis,limit', [('x',1024), ('y',512)])
def test_close_arm_requires_two_native_pixels_on_the_correct_axis(axis,limit):
    tiny = (.25,.25,.25+4/1024,.25+4/512)
    assert not regions.separated(tiny, move(tiny, **{axis:5/limit}), SIZE, True)
    assert regions.separated(tiny, move(tiny, **{axis:6/limit}), SIZE, True)


def test_both_witnesses_must_clear_fixed_boxes_and_be_reserved_after_selection():
    # The supporting box is closer to the fixed mark than the stronger proposal.
    first = move(LEFT, x=.11)
    witness = move(first, x=-.02)
    data = views()
    data[0][0] = head((.95, first))
    data[0][1] = head((.9, witness))
    assert len(pairs(data)) == 1
    assert regions.pick([mark(LEFT)], pairs(data), SIZE) == []
    data[0][0] = head((.95, first), (.8, LEFT))
    data[0][1] = head((.9, witness), (.75, LEFT))
    assert [r['box'] for r in regions.pick([], pairs(data), SIZE)] == [first]


def test_one_shared_witness_cannot_justify_two_spatially_separate_hypotheses():
    outer = move(LEFT, x=.1)
    bridge = (LEFT[0], LEFT[1], outer[2], LEFT[3])
    data = views()
    data[0][0] = head((.92, LEFT), (.85, outer))
    data[0][1] = head((.9, bridge))
    assert len(pairs(data)) == 2
    assert [r['box'] for r in regions.pick([], pairs(data), SIZE, near=True)] == [LEFT]


def test_cap_and_relative_gap_only_affect_their_own_comparisons():
    data = views()
    items = [(.9-i*.1, move(LEFT, x=x)) for i,x in enumerate((.08,.25,.41,.62))]
    for m in (0, 1):
        data[0][m] = head(*items)
    result = regions.decide([mark(LEFT)], data, SIZE)
    assert [p['box'] for p in result['all_single']] == [LEFT, items[1][1]]
    assert [p['box'] for p in result['all_wide'][1:]] == [box for _,box in items[1:]]
    assert [p['box'] for p in result['all_near'][1:]] == [box for _,box in items[:3]]
    ids = [w for p in result['all_near'][1:] for w in p['witnesses']]
    assert len(ids) == len(set(ids)) == 2*regions.MAX_EXTRA


def test_adjacent_exposure_preserves_fixed_and_only_keeps_current_matching_location():
    fixed = [mark(LEFT)]
    present = mark(move(RIGHT,x=1/128), .64)
    now = [*fixed,present,mark(move(LEFT,y=.4))]
    assert regions.repeat(None,now,fixed) == fixed
    assert regions.repeat([mark(RIGHT)],now,fixed) == [*fixed,present]
    assert regions.repeat([mark(move(RIGHT,x=.05))],now,fixed) == fixed
    assert regions.repeat([mark(RIGHT)],fixed,fixed) == fixed
    with pytest.raises(ValueError,match='Primary'):
        regions.repeat([],now,[mark(RIGHT)])


def test_any_competitor_in_either_exposure_blocks_link_even_with_low_overlap():
    target = mark(LEFT)
    competitor = mark(move(LEFT,x=.06))
    assert regions.repeat([target,competitor],[target],[]) == []
    assert regions.repeat([target],[target,competitor],[]) == []
    assert regions.repeat([target],[competitor,target],[competitor]) == [competitor]


@pytest.mark.parametrize('bad', [
    dict(peak=(nan, LEFT), proposals=[]),
    dict(peak=(.8, (0,0,0,1)), proposals=[]),
    dict(peak=(.8, LEFT), proposals=[mark(LEFT,.81)]),
    dict(peak=(.8, LEFT), proposals=[mark(LEFT,.1), mark(RIGHT,.2)]),
    dict(peak=(.8, LEFT), proposals=[mark(LEFT,.049)]),
    dict(peak=(.8, LEFT), proposals=[mark((.2,.3,inf,.5))]),
    dict(peak=(.8, LEFT), proposals=[mark(LEFT)]*33),
])
def test_corrupt_input_cannot_produce_partial_results(bad):
    data = views()
    data[-1][-1] = bad
    with pytest.raises(ValueError):
        regions.decide([],data,SIZE)


def test_incomplete_model_outputs_and_bad_baseline_rejected():
    data = views()
    for bad in (data[:4], data[:4]+[data[-1][:2]]):
        with pytest.raises(ValueError,match='Missing views'):
            regions.decide([],bad,SIZE)
    with pytest.raises(ValueError,match='baseline'):
        regions.pick([mark((.5,.5,.1,.1))],[],SIZE)


@pytest.mark.parametrize('size,maximum', [((0,512),1), ((True,512),1), ((1024,),1),
                                          (SIZE,0), (SIZE,4), (SIZE,True)])
def test_bad_dimensions_or_review_limit_rejected(size,maximum):
    with pytest.raises(ValueError):
        regions.pick([],[],size,maximum=maximum)
