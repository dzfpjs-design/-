from scripts.fire_track_growth import tracks, compare


def test_short_anchored_expansion_only():
    before = [(.2, .3, .3, .4)]
    after = [(.16, .21, .34, .4)]
    assert not tracks(before, after, 60, False)
    assert tracks(before, after, 60, True) == {(0, 0)}
    assert not tracks(before, after, 91, True)
    assert not tracks(before, before, 241, True)
    assert not tracks(after, before, 60, True)
    assert not tracks(before, [(.16, .25, .34, .44)], 60, True)


def test_one_box_cannot_continue_two_plumes_even_when_one_is_unlabelled():
    a = (.2, .3, .3, .4)
    b = (.16, .21, .34, .4)
    c = (.7, .2, .81, .3)
    assert tracks([a, c], [c, b, a], 60, True) == {(1, 0)}
    assert tracks([a, b, c], [c, b], 60, True) == {(2, 0)}
    assert tracks([a, c], [c, b, a], 60, False) == {(0, 2), (1, 0)}


def test_missing_detections_cannot_count_as_safe_separation():
    item = dict(pool='archive', dt=60, same_plume=False, a=dict(digest='x', index=0),
                b=dict(digest='y', index=1))
    result = compare([item], {}, {'x': {0: 0}, 'y': {}})
    assert result == {'archive/different': {'pairs': 1, 'missing': 1}}
