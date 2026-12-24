"""Offline same-frame controls. All inputs are synthetic, with no model or archive access."""

import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('PIL')

from scripts import fire_sage_control as control
from scripts.fire_sage import box, fingerprint
from scripts.fire_sage_control_score import compare, summarize


def grid(*scores):
    return np.array([*scores, *([0] * (45 - len(scores)))], dtype=np.float32).tolist()


def test_regions_strict_float32_threshold_and_invalid_grids():
    threshold = np.float32(0.9)
    above = np.nextafter(threshold, np.float32(1))
    assert control.regions(grid(threshold, above, 1)) == [1, 2]
    for bad in (grid()[:-1], grid(np.nan), grid(np.inf), grid(-0.1), grid(1.1)):
        with pytest.raises(ValueError, match="Invalid tile"):
            control.regions(bad)


def test_missing_checkpoint_cannot_be_silently_omitted(tmp_path, monkeypatch):
    def pairs(root, archive):
        for n in range(612):
            yield "window", "a", n * 60, root, {"digest": str(n)}, {"digest": str(n - 1)}, {"gap": 60}

    monkeypatch.setattr(control, "comparison", pairs)
    with pytest.raises(ValueError, match="Incomplete control run"):
        control.run(tmp_path, tmp_path, tmp_path / "replay")
    assert not (tmp_path / "replay" / "paired.json").exists()


def test_checkpoint_replacement_and_modified_nonpeak_rejected():
    actual = grid(1, 0.4)
    baseline = dict(response=True, score=1, box=box(0), scores=actual)
    result = dict(actual=actual.copy(), still=grid())
    record = dict(id="a", hash=fingerprint(["a", result]), result=result)
    assert control.validate(record, "a", baseline) == result
    with pytest.raises(ValueError, match="Broken checkpoint"):
        control.validate(record, "b", baseline)
    result["actual"][1] = 0.5
    with pytest.raises(ValueError, match="Broken checkpoint"):
        control.validate(record, "a", baseline)
    record["hash"] = fingerprint(["a", result])
    with pytest.raises(ValueError, match="Changed reference"):
        control.validate(record, "a", baseline)


def observation():
    return dict(source="window", group="a", stamp=120, gap=60, previous="prev",
                actual=grid(1, 0.95), still=grid(1))


def test_correct_secondary_region_does_not_make_the_peak_a_hit():
    stats = compare(observation(), box(1))
    assert stats["actual"]["center"] and not stats["actual"]["top_center"]
    assert not stats["common"]["center"] and stats["residual"]["top_center"]
    assert stats["same_peak"] and stats["peak_still"]
    assert "new_since_prior" not in stats
    assert summarize({("a", 120): stats})["new_since_prior"]["eligible"] == 0


@pytest.mark.parametrize("gap", [-60, 0, True, 47, 73])
def test_malformed_or_reversed_clocks(gap):
    with pytest.raises(ValueError, match="interval"):
        compare(observation() | dict(gap=gap))


def test_neighboring_tiles_can_cover_the_same_center_but_count_only_once():
    overlap = [box(1)[0], box(0)[1], box(0)[2], box(0)[3]]
    prior = dict(source="window", group="a", stamp=60, current="prev", actual=grid(1))
    stats = compare(observation(), overlap, prior)
    assert stats["common"]["center"] and stats["new_since_prior"]["center"]
    counts = summarize({("a", 120): stats})["actual"]
    assert counts["tiles"] == 2 and counts["centers"] == counts["responses"] == 1


@pytest.mark.parametrize("change", [{"group": "b"}, {"stamp": 61}, {"current": "other"}, {"source": "joint"}])
def test_predecessor_must_match_source_view_time_and_digest(change):
    prior = dict(source="window", group="a", stamp=60, current="prev", actual=grid())
    with pytest.raises(ValueError, match="Wrong history"):
        compare(observation(), predecessor=prior | change)
