"""Synthetic geometry and split checks, independent of cameras and archives."""
from math import exp, inf, nan

import pytest

pytest.importorskip('numpy')
from scripts import fire_continuity_model as model


BOX = (.1, .2, .3, .4)
OTHER = (.6, .2, .8, .4)


def frame(site, group, utc_day):
    return dict(site=site, group=group, stamp=utc_day * 86400)


def test_partition_excludes_site_and_both_dates_for_entire_held_group():
    # Two held photos straddle midnight. An archive day can appear in either format.
    frames = {
        'start': frame('north', '20240403_north', 3),
        'end': frame('north', '20240403_north', 4),
        'site': frame('north', '20240409_north', 9),
        'date': frame('south', 'south_2024-04-03', 2),
        'utc1': frame('west', 'west_2024-04-02', 3),
        'utc2': frame('east', '20240405_east', 4),
        'clear': frame('lake', '20240408_lake', 8),
    }
    folds = list(model.partitions(frames))
    assert sorted(k for held, _ in folds for k in held) == sorted(frames)
    assert (['start', 'end'], ['clear']) in folds
    for held, train in folds:
        for a in held:
            for b in train:
                assert frames[a]['site'] != frames[b]['site']
                assert all(x != y for x, y in zip(model.dates(frames[a]), model.dates(frames[b])))


@pytest.mark.parametrize('other, reason', [
    (frame('east', '20240403_north', 5), 'Mixed camera'),
    (frame('', '20240403_north', 5), 'Mixed camera'),
    (frame('east', 'missing_date', 5), 'Missing recorded date'),
    (frame('east', '20240404_east', 3), 'Contaminated fold'),
])
def test_bad_or_empty_fold_rejected(other, reason):
    with pytest.raises(ValueError, match=reason):
        list(model.partitions({'a': frame('north', '20240403_north', 3), 'b': other}))


def views():
    return [[(0., None)] * 3 for _ in range(5)]


def test_tile_repeats_do_not_act_as_independent_detectors():
    data = views()
    for view in data:
        view[0] = (.8, BOX)
    assert not model.candidates(data)
    data[0][1] = (.19, OTHER)
    assert not model.candidates(data)
    data[0][1] = (.05, BOX)
    single = views()
    single[0] = data[0]
    ref = model.candidates(single)[0]
    assert ref.strength == pytest.approx(.2)
    for region in model.candidates(data):
        assert region.strength == ref.strength
        assert region.box == pytest.approx(BOX)


def test_candidate_score_thresholds_and_broad_background():
    data = views()
    data[1][0], data[4][1] = (.199, BOX), (.05, BOX)
    assert not model.candidates(data)
    data[1][0], data[4][1] = (.2, BOX), (.049, BOX)
    assert not model.candidates(data)
    data[4][1] = (.05, BOX)
    assert model.candidates(data)[0].strength == pytest.approx(.1)
    data[1][0] = data[4][1] = (.95, (0., 0., .5, .3))
    assert not model.candidates(data)


@pytest.mark.parametrize('entry', [
    (True, BOX), (-.01, BOX), (nan, BOX), (1.01, BOX), (.9, (0., .1, 1., 1.1)),
    (.9, (.2, .1, .2, .4)), (.01, (.5, nan, .9, 1.)),
])
def test_invalid_prediction_rejected_even_if_weak(entry):
    data = views()
    data[4][2] = entry
    with pytest.raises(ValueError, match='Invalid model output'):
        model.candidates(data)


def test_incomplete_views_rejected():
    data = views()
    for incomplete in (data[:-1], data + [data[0]], data[:-1] + [data[-1][:-1]]):
        with pytest.raises(ValueError, match='Incomplete views'):
            model.candidates(incomplete)


def test_refinement_bounded_roundtrip_and_fallback():
    truth = (.11, .19, .32, .4)
    assert model.refine(BOX, model.delta(BOX, truth)) == pytest.approx(truth)
    assert model.refine(BOX, (10, 0, 0, 0)) == pytest.approx((.14, .2, .34, .4))
    assert model.refine(BOX, (0, -10, 0, 0)) == pytest.approx((.1, .16, .3, .36))
    assert model.refine(BOX, (10, -10, 0, 0)) == BOX  # combined shift fails IoU
    x, y, w, h = model.shape(model.refine(BOX, (0, 0, 20, 0)))
    assert (x, y, w, h) == pytest.approx((.2, .3, .2*exp(.4), .2))
    assert model.refine((0., .8, .2, 1.), (-1, 1, 0, 0)) == pytest.approx((0., .84, .16, 1.))
    assert model.refine(BOX, (0, 0, 1, 1)) == BOX  # IoU below 0.5
    broad = (.2, .2, .6, .5)
    assert model.refine(broad, (0, 0, .4, 0)) == broad  # area would exceed 0.15


@pytest.mark.parametrize('bad', [(0, 0), (nan, 0, 0, 0), (0, 0, inf, 0)])
def test_malformed_adjustment_rejected(bad):
    with pytest.raises(ValueError, match='Invalid adjustment'):
        model.refine(BOX, bad)


def test_prior_only_breaks_close_ties_among_current_qualified_regions():
    # Identity quality and zero adjustment give explicit, deterministic scores.
    fit = dict(quality=dict(mean=[0.], scale=[1.], beta=[0., 1.]),
               adjustment=dict(mean=[0.], scale=[1.], beta=[[0.]*4, [0.]*4]))
    def pair(score):
        return [model.Region(BOX, .9, (.45,)), model.Region(OTHER, .8, (score,))]
    assert all(v is None for v in model.choose([], fit, OTHER).values())
    weak = model.choose(pair(.399)[1:], fit, OTHER)
    assert weak['consensus'] == OTHER
    assert weak['ranked'] is weak['recent'] is weak['refined'] is None
    assert model.choose(pair(.4), fit)['recent'] == pytest.approx(BOX)
    tied = model.choose(pair(.4), fit, OTHER)
    assert tied['ranked'] == BOX
    assert tied['recent'] == pytest.approx(OTHER)
    assert model.choose(pair(.6), fit, BOX)['recent'] == pytest.approx(OTHER)


def test_fit_weights_each_photo_once_and_masks_unlocalized_offsets():
    close = model.Region(BOX, .8, (1., 5.))
    missed = model.Region(OTHER, .7, (0., 5.))
    rows = model.training_rows(['a', 'b'], {'a': [close], 'b': [missed]},
                               {'a': [OTHER, BOX], 'b': [BOX]})
    assert [row[2] for row in rows] == [1., 0.]
    original = model.fit(rows)
    repeated = model.fit(rows + [rows[0]] * 29)
    assert repeated['quality']['mean'] == pytest.approx([.5, 5.])
    for region in (close, missed):
        for name in ('quality', 'adjustment'):
            assert model.predict(repeated[name], region.features) == pytest.approx(
                model.predict(original[name], region.features))
        assert model.predict(original['adjustment'], region.features) == pytest.approx([0.] * 4)
    assert model.choose([missed, close], repeated)['ranked'] == BOX


def test_invalid_training_sets_and_offset_clipping():
    with pytest.raises(ValueError, match='Missing training label'):
        model.training_rows(['x'], {'x': []}, {'x': []})
    with pytest.raises(ValueError, match='No training candidates'):
        model.fit([])
    with pytest.raises(ValueError, match='No localized'):
        model.fit([('x', (1.,), .149, (0.,) * 4)])
    fit = model.fit([('x', (1.,), .15, (1., -1., 0., .2))])
    assert model.predict(fit['adjustment'], (1.,)) == pytest.approx([.7, -.7, 0., .2])
