"""Small synthetic controls. No model, private corpus, camera or database."""
import pytest

pytest.importorskip('numpy')
pytest.importorskip('cv2')
from scripts import fire_area_match_score as score


LEFT = [.1, .2, .2, .3]
RIGHT = [.6, .2, .7, .3]
OTHER = [.3, .6, .4, .7]


def candidates(*boxes):
    return [dict(box=box, score=.8) for box in boxes]


def frame(stamp, site='a'):
    return dict(stamp=stamp, pool='concurrent', site=site, boxes=[LEFT, RIGHT])


def relations(a, b, dt, *, swap=False):
    return [dict(a=dict(digest=a, index=i), b=dict(digest=b, index=j),
                 same_plume=(i == j) != swap, dt=dt, pool='concurrent')
            for i in range(2) for j in range(2)]


def test_only_confirmed_extra_primary_from_same_run():
    result = dict(smoke_probability=.5, alarm=True, category='alert', visibility='detail',
                  signal_missing=False, view_changed=False, observation_issue=None,
                  box=LEFT, follow_up_box=LEFT, secondary_score=.9, secondary_box=OTHER,
                  other_primary=[dict(score=.5, box=RIGHT)])
    assert [p['box'] for p in score.primary(result, (.5, LEFT))] == [LEFT, RIGHT]
    result['other_primary'][0]['score'] = .4999
    assert [p['box'] for p in score.primary(result, (.5, LEFT))] == [LEFT]
    with pytest.raises(ValueError, match='location'):
        score.primary(result, (.5, RIGHT))
    with pytest.raises(ValueError, match='threshold'):
        score.primary(result, (.49, LEFT))
    result['visibility'] = 'limited'
    assert not score.primary(result, (.5, LEFT))


def test_swapped_order_extra_link_and_outside_window(monkeypatch):
    monkeypatch.setattr(score.runtime, 'compatible', lambda a, b: True)
    frames = {'a': frame(0), 'b': frame(240), 'c': frame(510)}
    proposals = {'a': candidates(RIGHT, LEFT), 'b': candidates(LEFT, RIGHT),
                 'c': candidates(LEFT, RIGHT)}
    report = score.evaluate(frames, dict.fromkeys(frames, b'jpeg'), proposals,
                            relations('a', 'b', 240) + relations('b', 'c', 270))
    methods = report['methods']
    assert methods['manual']['all']['correct'] == 2
    assert methods['manual']['all']['after_extra_correct'] == 0
    assert methods['top1']['all']['missed'] == methods['top1']['all']['missing_box'] == 2
    result = methods['primary']['all']
    assert result == methods['primary']['concurrent']
    assert result['same'] == result['correct'] == result['cross'] == 2
    assert result['missed'] == result['cross_link'] == 0
    assert result['after_extra'] == result['after_extra_correct'] == 1
    assert result['outside_same'] == result['outside_cross'] == 2
    assert result['outside_after_extra'] == result['outside_photos'] == 1


def test_cross_links_and_unmatched_predictions_do_not_earn_credit(monkeypatch):
    monkeypatch.setattr(score.runtime, 'compatible', lambda a, b: True)
    frames = {'a': frame(0), 'b': frame(60)}
    proposals = {k: candidates(OTHER, LEFT) for k in frames}
    result = score.evaluate(frames, dict.fromkeys(frames, b'photo'), proposals,
                            relations('a', 'b', 60, swap=True))['methods']['primary']['all']
    assert result['missed'] == 2 and result['correct'] == 0
    assert result['cross_link'] == result['after_extra_cross_link'] == 1
    assert result['unverified'] == 1


def test_competitor_and_wrong_view_not_removed_by_labels(monkeypatch):
    monkeypatch.setattr(score.runtime, 'compatible', lambda a, b: b != b'other')
    frames = {'a': frame(0), 'b': frame(60), 'x': frame(100, site='different')}
    photos = {'a': b'a', 'b': b'b', 'x': b'other'}
    # Only a small overlap with LEFT on the other frame, below annotation IoU.
    competitor = [.19, .21, .29, .31]
    proposals = {'a': candidates(LEFT, RIGHT), 'b': candidates(LEFT, competitor),
                 'x': candidates(LEFT, RIGHT)}
    report = score.evaluate(frames, photos, proposals, relations('a', 'b', 60))
    result = report['methods']['primary']['all']
    assert result['correct'] == 0 and result['geometry'] == result['missing_box'] == 1
    controls = report['concurrent_wrong_view']
    assert controls['photo_pairs'] == 2 and controls['primary_geometry'] > 0
    assert controls['compatible'] == controls['primary_accepted'] == 0


def test_background_rejection_is_a_miss_for_located_positives(monkeypatch):
    monkeypatch.setattr(score.runtime, 'compatible', lambda a, b: False)
    frames = {'a': frame(0), 'b': frame(60)}
    result = score.evaluate(frames, dict.fromkeys(frames, b'jpeg'),
                            {k: candidates(LEFT, RIGHT) for k in frames},
                            relations('a', 'b', 60))['methods']['primary']['all']
    assert result['background_rejected'] == 1
    assert result['same_located'] == result['background'] == result['missed'] == 2
    assert result['correct'] == result['after_extra_correct'] == 0
