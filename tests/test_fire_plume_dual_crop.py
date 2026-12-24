"""Synthetic crop and camera histories only. No images or model sessions."""
import json

import pytest

pytest.importorskip("numpy")
pytest.importorskip("PIL")
pytest.importorskip("cv2")
pytest.importorskip("onnxruntime")

from scripts import fire_plume_dual_crop as crop, fire_plume_dual_score as scoring


def cell(index=0, near=.9, wide=.8):
    region = crop.sage.box(index)
    return dict(near=[near, region], wide=[wide, region])


def test_checkpoint_binds_plan_image_scales_and_exact_cells(tmp_path):
    path = tmp_path / "cells.json"
    values = {"0": cell(), "2": dict(near=None, wide=None)}
    doc = dict(values=values, checksum=crop.digest(["plan", "photo", values]))
    path.write_text(json.dumps(doc))
    assert crop.verify(path, "plan", "photo", [2, 0]) == values
    for token, key in (("old", "photo"), ("plan", "other")):
        with pytest.raises(ValueError, match="checkpoint"):
            crop.verify(path, token, key, [0, 2])
    with pytest.raises(ValueError, match="cell"):
        crop.verify(path, "plan", "photo", [0])
    values["2"].pop("wide")
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="checkpoint"):
        crop.verify(path, "plan", "photo", [0, 2])
    doc["checksum"] = crop.digest(["plan", "photo", values])
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="crop comparison"):
        crop.verify(path, "plan", "photo", [0, 2])


@pytest.mark.parametrize("bad", [
    [.8, crop.sage.box(5)], [.8, [-.1, .29, .2, .32]], [.8, [.04, .29, .04, .32]],
    [float("nan"), crop.sage.box(0)], [.0009, crop.sage.box(0)], [1.1, crop.sage.box(0)],
])
def test_proposals_must_be_in_bounds_and_centered_in_the_requested_tile(bad):
    with pytest.raises(ValueError, match="location"):
        crop.validate({"0": dict(near=None, wide=bad)}, [0])


def test_rank_by_weaker_scale_then_lower_index_and_keep_near_box():
    scores = {"3": cell(3), "1": cell(1, .8, .98), "0": cell(0, .99, .51)}
    assert scoring.choose(scores, None, "new-both") == dict(tile=1, score=.8, region=crop.sage.box(1))
    assert scoring.choose(scores, [1], "new-both")["tile"] == 3
    assert scoring.choose(scores, [1], "all-both")["tile"] == 1
    assert scoring.choose(scores, [], "new-near")["tile"] == 0
    assert scoring.choose(scores, [0, 1, 3], "new-both") is None
    assert scoring.choose(scores, None, "original") is None


def test_both_scores_and_overlap_must_pass_in_the_same_cell():
    # Nested boxes with exact binary coordinates and an area ratio of 3/10.
    small, large = [0, .3125, 3/256, .375], [0, .3125, 10/256, .375]
    scores = {"0": dict(near=[.5, small], wide=[.5, large])}
    assert scoring.choose(scores, None, "new-both") == dict(tile=0, score=.5, region=small)
    for wide in (None, [.499, large], [.95, [0, .3125, 11/256, .375]]):
        scores["0"]["wide"] = wide
        scores["1"] = cell(1, .49, .98)
        assert scoring.choose(scores, None, "new-both") is None
        assert scoring.choose(scores, None, "new-near")["region"] == small


def frame(at, key, previous, group="A", source="window"):
    return dict(source=source, group=group, at=at, key=key, previous=previous,
                tiles=[0], scores={"0": cell()})


def temporal(rows):
    return {(r["source"], r["group"], r["at"]): (r["key"], None) for r in rows}


def test_no_history_is_not_a_negative_and_unrelated_cameras_never_supply_history():
    rows = [frame(60, "a", [0, "start"]), frame(120, "b", [60, "a"]),
            frame(120, "c", [60, "missing"], group="B"),
            frame(120, "d", [60, "other"], source="france50"),
            frame(240, "e", [180, "gap"])]
    out = scoring.predict(rows, temporal(rows))
    assert [r["history"] for r in out] == [False, True, False, False, False]
    assert [bool(r["results"]["new-both"]) for r in out] == [True, False, True, True, True]
    assert out[1]["results"]["all-both"]["tile"] == 0


def test_existing_prompt_always_wins_and_cannot_be_silently_rebound():
    rows = [frame(60, "a", [0, "start"])]
    key = ("window", "A", 60)
    original = crop.sage.box(7)
    result, = scoring.predict(rows, {key: ("a", original)})
    for arm in scoring.ARMS:
        assert result["results"][arm] == dict(region=original, score=None, tile=None)
    with pytest.raises(ValueError, match="temporal"):
        scoring.predict(rows, {key: ("different", original)})


@pytest.mark.parametrize("at,prior,error", [
    (60, [0, "zero"], "order"), (107, [60, "a"], "clock"), (133, [60, "a"], "clock"),
    (120, [60, "b"], "clock"), (120, [60, "changed"], "source photo"), (120, None, "without"),
])
def test_reject_broken_time_or_photo_link(at, prior, error):
    rows = [frame(60, "a", [0, "zero"]), frame(at, "b", prior)]
    with pytest.raises(ValueError, match=error):
        scoring.predict(rows, {**temporal(rows), ("window", "A", 60): ("a", None)})


@pytest.mark.parametrize("offset,truth,expected", [
    (-1, None, "early"), (0, None, "unlabeled"), (0, [.5, .5, 1, 1], "wrong"),
    (0, [0, 0, .5, .5], "before_60"), (59, [0, 0, .25, .5], "before_60"),
    (60, [0, 0, .5, .5], "at_60"), (61, [0, 0, .5, .5], "missed"),
])
def test_first_prompt_cannot_be_replaced_by_a_later_correct_location(offset, truth, expected):
    box = [0, 0, .5, .5]
    signal = {"new-both": dict(region=box)}
    rows = [dict(offset=-60, truth=None, results={"new-both": None}),
            dict(offset=offset, truth=truth, results=signal)]
    if offset < 60:
        rows.append(dict(offset=60, truth=box, results=signal))
    assert scoring.first_location(rows, "new-both") == expected
