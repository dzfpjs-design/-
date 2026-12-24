"""Deterministic offline examples. No camera, account or production service."""
from copy import deepcopy
from io import BytesIO

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
from PIL import Image

from scripts import fire_first_frame_review as review, fire_first_frame_score as score

SIZE = (1000, 600)
A = (.25, .25, .30, .30)
B = (.72, .25, .77, .30)
EDGE = (.25, .55, .30, .60)


def heads(*entries):
    result = [[dict(peak=[0., None], proposals=[]) for _ in range(3)] for _ in range(5)]
    for tile, model, probability, box in entries:
        result[tile][model] = dict(peak=[probability, box], proposals=[dict(score=probability, box=box)])
    return result


def test_cut_requires_both_on_an_internal_seam():
    for box, tile, other, expected in [
        (EDGE, 1, 1, True), (EDGE, 1, 0, False),
        ((0., .18, .05, .24), 1, 1, False), (A, 1, 1, False),
    ]:
        views = heads((tile, 1, .6, box), (other, 2, .25, box))
        arms, flags = review.rank([], views, SIZE, SIZE, None)
        assert flags == [dict(truncated=expected, change=None)]
        assert len(arms["peak_strong"]) == 1
        assert bool(arms["intact"]) != expected
        assert arms["intact"] == arms["priority"]


def test_local_change_requires_both_flanks_and_can_be_dark():
    field = np.full((600, 1000), 25, dtype=np.int16)
    assert review.local_change(field, A) is False
    field[150:180, 250:300] = 8
    assert review.local_change(field, A) is True
    field[:, :240] = 8
    assert review.local_change(field, A) is False
    assert review.local_change(field, (0., .3, .1, .4)) is None
    assert review.local_change(field, (.1, .2, .101, .3)) is None


def test_supplement_cannot_replace_the_strong_pair_or_original():
    fixed = [dict(box=(.46, .25, .51, .30), score=.8)]
    original = deepcopy(fixed)
    views = heads((1, 1, .55, A), (1, 0, .2, A), (2, 0, .4, B), (2, 2, .39, B))
    delta = np.zeros((600, 1000), dtype=np.int16)
    delta[150:180, 720:770] = 50
    choices, flags = review.rank(fixed, views, SIZE, SIZE, delta)
    assert all(rows[:1] == original for rows in choices.values()) and fixed == original
    assert flags == [dict(truncated=False, change=False)]
    assert choices["priority"] == fixed
    assert choices["expanded"][:2] == choices["peak_strong"]
    assert [v["box"] for v in choices["expanded"][1:]] == [A, B]
    first, _ = review.rank(fixed, views, SIZE, SIZE, None)
    assert first["expanded"] == first["peak_strong"] == first["priority"]


def test_no_cross_camera_or_future_difference():
    old = dict(id="old", camera="a", group="g", stamp=100)
    for new in (dict(old, id="x", camera="b", stamp=110), dict(old, id="x", stamp=90),
                dict(old, id="x", stamp=300), dict(old, id="x", group="other", stamp=110)):
        assert review.difference((old, b"unused"), new, b"unused") is None


def test_ordinal_rejects_duplicate_or_incomplete_clip():
    photo = BytesIO()
    Image.new("RGB", (128, 80)).save(photo, "JPEG")
    raw = photo.getvalue()
    views = heads((1, 1, .56, A), (1, 0, .3, A))
    peaks = [[h["peak"] for h in v] for v in views]
    record = dict(id="a", group="clip", camera="clip", window=1, frame=0), peaks, raw
    predictions, flags = review.compare([record])
    assert flags["a"]["predecessor"] is None and predictions["a"]["peak_strong"]
    with pytest.raises(ValueError, match="Repeated"):
        review.compare([record, record])
    with pytest.raises(ValueError, match="Incomplete"):
        score.controls(predictions, flags, set(), 1)


def sample():
    timeline, frames, choices, results, joins = [], {}, {}, {}, {}
    for key, moment, box in (("a", 0, B), ("b", 60, A)):
        target = dict(group="g", stamp=120+moment)
        timeline.append(dict(key=key, t=moment, truth=[A], **target))
        frames[key] = dict(boxes=[A], **target)
        views = heads((0, 1, .6, box), (0, 2, .3, box))
        choices[key], _ = review.rank([], views, SIZE, SIZE, None)
        results[key] = dict(views=views)
        joins[key] = key
    return timeline, frames, choices, results, joins


def test_minute_endpoint_and_single_group_with_reversed_order():
    timeline, *args = sample()
    tally, groups = score.first_minute(timeline[::-1], *args)
    assert tally["59"]["peak_strong"]["hit_groups"] == 0
    assert tally["60"]["peak_strong"] == dict(groups=1, frames=2, hit_groups=1, hit_frames=1,
                                             missed=0, first_60=1)
    assert score.diagnose(groups) == {"selected":1}
    with pytest.raises(ValueError, match="Detached"):
        score.first_minute(timeline + timeline, *args)
    timeline[0]["t"] = 1
    with pytest.raises(ValueError, match="Detached"):
        score.first_minute(timeline, *args)


def test_centered_and_nonwinning_boxes_do_not_count_as_selected():
    timeline, frames, choices, results, joins = sample()
    results["a"]["views"][0][1]["proposals"].append(dict(score=.09, box=A))
    tally, groups = score.first_minute(timeline[:1], frames, choices, results, joins)
    assert score.diagnose(groups) == {"not_selected":1}
    assert tally["60"]["peak_available"]["hit_groups"] == 0
    for box, reason in [((.26,.26,.28,.28), "center_only"), ((.28,.28,.36,.36), "overlap_only"),
                        (B, "no_overlap")]:
        results["a"]["views"] = heads((0, 1, .1, box))
        _, groups = score.first_minute(timeline[:1], frames, choices, results, joins)
        assert score.diagnose(groups) == {reason:1}
