"""Synthetic geometry and split contracts only. No labels from the unopened collections."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from scripts import fire_extent_model as model, fire_extent_replay as replay
from scripts import fire_cross_scale_review as cross
from scripts import fire_extent_score as scoring

A = (.25, .25, .30, .30)
B = (.75, .25, .81, .31)
SIZE = (1080, 720)


def views(*entries):
    result = [[dict(peak=[0., None], proposals=[]) for _ in range(3)] for _ in range(5)]
    for tile, detector, score, box in entries:
        result[tile][detector] = dict(peak=[score, box], proposals=[dict(score=score, box=box)])
    return result


def test_positive_and_unknown_and_earlier_comparison_frames_are_distinct():
    rows = [dict(group="g", digest=str(i), t=t, target=positive, box=box)
            for i,(t,positive,box) in enumerate([
                (0,True,A), (0,True,None), (-305,True,None), (60,False,None),
                (-1200,False,None),(-620,False,None),(-300,False,None),(-330,False,None)])]
    assert [r["digest"] for r in replay.select(rows)] == ["0","4","5"]
    with pytest.raises(ValueError, match="Training split"):
        model.fit([dict(rows[0], split="valid")], {})


def test_date_guard_accounts_for_day_rollover_and_repeated_files():
    old = dict(group="20200101_old", stamp=1577923200, digest="old")
    new = dict(group="20200201_next", stamp=1580515200, digest="new")
    replay.separate([old], [new])
    for bad in (dict(new, group="20200101_next"), dict(new, group="20200102_next"),
                dict(new, stamp=old["stamp"]), dict(new, digest="old")):
        with pytest.raises(ValueError, match="overlap"):
            replay.separate([old], [bad])


def test_size_and_translation_bounds_are_not_interchangeable():
    bigger = (.225, .225, .325, .325)
    assert model.ceiling(A, bigger) == pytest.approx((1., .25))
    resize, move = model.ceiling(A, (.45,.45,.50,.50))
    assert resize < .5 and move == pytest.approx(1.)
    for a,b in [(A,B),(A,bigger), ((0.,0.,.125,.125),(.001,.001,.02,.02)),(A,(.1,.21,.32,.38))]:
        assert model.ceiling(a,b)[0] + 1.e-10 >= max(model.iou(v,b) for v in model.sizes(a) if v)


def test_sparse_or_repeated_one_day_never_overrides_a_position():
    frame = views((1,2,.41,A))
    items = model.peaks(frame)
    gt = (.225, .225, .325, .325)
    samples = [dict(split="train",target=True,box=gt,digest=str(i),event="one") for i in range(11)]
    data = {r["digest"]:views((1,0,.41,A),(1,1,.41,A),(1,2,.41,A)) for r in samples}
    records = model.fit(samples, data)
    assert model.Estimator(records).estimate(items[0],items) == A
    for r in records:
        r["day"] = r["key"]
    changed = model.Estimator(records).estimate(items[0],items)
    assert model.iou(changed,gt) > model.iou(A,gt)
    assert model.shape(changed)[:2] == pytest.approx(model.shape(A)[:2])
    records[0]["utility"][0] = np.nan
    with pytest.raises(ValueError, match="calibration"):
        model.Estimator(records)


def test_supplement_never_duplicates_or_replaces_a_strong_or_primary_location():
    model_echo = SimpleNamespace(estimate=lambda p,items:p.box)
    repeated = views((0,2,.25,A),(1,2,.6,A))
    choices = model.decide([], repeated, SIZE, model_echo)
    assert not choices["strong"] and len(choices["supplement"]) == 1
    assert not cross.corroborate([], repeated)
    fixed = [dict(score=.9, box=B)]
    keep = deepcopy(fixed)
    for rows in model.decide(fixed, repeated, SIZE, model_echo).values():
        assert rows == keep
    corroborated = views((0,2,.25,A),(1,2,.6,A),(2,1,.33,A))
    strong = model.decide([], corroborated, SIZE, model_echo)["strong"]
    assert len(strong) == 1 and cross.corroborate(strong, corroborated) == strong


def test_extra_scale_must_match_the_model_and_both_regions():
    pair = ((0,1,.28,A),(0,0,.22,A))
    assert not cross.corroborate([],views(*pair))
    assert not cross.corroborate([],views(*pair,(1,0,.29,B)))
    assert not cross.corroborate([],views(*pair,(0,2,.14,A)))
    assert not cross.corroborate([],views((1,1,.4,A),(2,0,.2,A),(3,1,.15,A)))
    third = cross.corroborate([], views(*pair,(1,0,.11,A)))
    assert len(third)==1 and len(third[0]["witnesses"])==3
    assert third[0]["box"]==A


def test_calibration_cannot_merge_an_existing_position_or_move_a_score():
    fixed = [dict(score=.8, box=(.32,.25,.42,.30))]
    content = views((0,1,.55,A),(0,2,.22,A))
    model_wide = SimpleNamespace(estimate=lambda p,items:(.18,.2,.37,.35))
    decisions = model.decide(fixed, content, SIZE, model_wide)
    assert decisions["strong_size"] == decisions["strong"]
    assert len(decisions["strong_size"]) == 2
    invalid = SimpleNamespace(estimate=lambda p,items:(.18,-.2,.37,.35))
    with pytest.raises(ValueError, match="adjustment"):
        model.decide(fixed, content, SIZE, invalid)


def test_missing_or_repeated_rows_cannot_be_scored():
    row = "k", views(), SIZE
    with pytest.raises(ValueError, match="Duplicate"):
        scoring.infer([row,row],None)
    with pytest.raises(ValueError, match="Missing"):
        scoring.infer([],None)
    with pytest.raises(ValueError, match="Unscored"):
        cross.compare([], {"k":{}})


def test_separate_gains_and_losses_when_counts_match():
    v = [dict(score=.6,box=A)]
    w = [dict(score=.5,box=B)]
    data = {"k":dict(near=v, strong=[], supplement=v, joint=w)}
    delta = cross.paired({"k":dict(boxes=[A,B])}, data)
    assert delta["near_only"] == delta["joint_over_near"] == 1
