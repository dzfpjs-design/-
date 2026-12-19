"""Selection, fallback and attribution regressions. No network or live workspace."""

from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path
import pytest

from scripts import fire_h09_budget_data as source
from scripts import fire_h09_budget_predict as predict
from scripts import fire_h09_budget_eval as evaluate
from scripts.fire_occurrence_source import publish
from scripts import fire_bushfire as agency


def modis(time="1308", loc=("-36.0", "148.2"), satellite="Aqua"):
    return [
        *loc,
        "322.8",
        "1.1",
        "1",
        "2023-07-11",
        time,
        satellite,
        "MODIS",
        "30",
        "61",
        "297",
        "8",
        "N",
        "0",
    ]


def test_annual_boundary_and_two_platforms_assigned_exactly_once():
    rows = [
        modis("1302"),
        modis("1303"),
        modis("1308", satellite="Terra"),
        modis("1730"),
    ]
    before = modis()
    before[5] = "2023-06-30"
    after = modis()
    after[5] = "2024-07-01"
    ref = source.reference([before, *rows, after])
    assert [len(ref[k]) for k in ("2023-07-11T1250", "2023-07-11T1300")] == [1, 2]
    assert sum(map(len, ref.values())) == 3
    with pytest.raises(ValueError, match="Ambiguous"):
        source.reference([modis(), modis()])


def test_draw_does_not_depend_on_strength_multiplicity_or_input_order():
    cat = {
        f"2023-07-{day:02}T{slot}": [dict(kind=0, xy=(3010, 4600), confidence=30, mw=0)]
        for day in range(1, 19)
        for slot in ("1300", "1310")
    }
    first = source.draw(cat)
    other = source.draw(
        {
            k: [dict(c, mw=9000, confidence=100) for c in v] * 25
            for k, v in reversed(cat.items())
        }
    )
    assert first == other
    assert len({r["key"][:10] for r in first if r["positive"]}) == 4
    assert sum(r["fixed"] for r in first) == 12
    assert not any(
        r["positive"]
        for r in source.draw(
            {"2023-07-13T1300": [dict(xy=(3020, 4560), confidence=100, kind=2)]}
        )
    )


def test_h09_identity_and_six_segments():
    names = source.required([dict(key="2024-01-04T1300")])
    assert len(names) == 6
    assert all(
        "HS_H09_20240104" in k
        and k.endswith("S0910.DAT.bz2")
        and v.startswith(source.H09 + "/")
        for k, v in names.items()
    )
    assert set(k.split("_")[3] for k in names) == {"1240", "1250", "1300"}


def test_no_file_or_receipt_substitution(tmp_path):
    p = tmp_path / "clip"
    p.write_bytes(b"BZh")
    publish(
        tmp_path / "clip.source",
        dict(size=3, url="registered", sha256=source.digest(b"BZh")),
    )
    with pytest.raises(ValueError, match="Frozen"):
        source.fetch(tmp_path, "clip", "changed")
    p.write_bytes(b"bad")
    with pytest.raises(ValueError, match="Frozen"):
        source.fetch(tmp_path, "clip", "registered")


def test_missing_pair_is_counted_without_opening_a_later_scan(tmp_path):
    key = "2023-07-01T1300"
    missing = dict.fromkeys(source.required([dict(key=key)]))
    assert len(predict.predict_one(tmp_path, key, missing, {})["missing"]) == 6


def test_zero_previous_budget_and_recurrent_exclusion():
    scores = {(3, 4): dict(blend=4.0), (6, 3): dict(blend=3.0)}
    row = predict.expansion(scores, set(), [], {(3, 4)})
    assert row["original"] == [] and row["extra"] == [(6, 3)]
    assert not predict.expansion(scores, {(6, 4)}, [], {(3, 4)})["extra"]


def test_fallback_keeps_original_and_respects_exclusion_halo():
    scores = {(6, 3): dict(blend=2.0), (4, 3): dict(blend=1.0)}
    row = predict.expansion(scores, set(), [(2, 3), (10, 3), (12, 3)], set())
    assert row["fallback"] == 1
    assert row["original"] == [(6, 3), (4, 3), (2, 3)]
    assert row["extra"] == []
    only = predict.expansion({}, set(), [(3, 4)], {(3, 4)})
    assert only["recurring"] == 1 and only["original"] == [(3, 4)] and not only["extra"]


def test_rank_extension_keeps_old_positions_in_order():
    scores = {(x, 1): dict(blend=10.0 - x) for x in range(1, 9)}
    row = predict.expansion(scores, {(1, 0)}, [(1, 5), (4, 5)], {(3, 1)})
    assert row["original"] == [(4, 1), (6, 1)]
    assert row["extra"] == [(8, 1)]


def test_polar_timestamp_uses_exact_scan_line_and_inclusive_360_seconds():
    t = datetime(2024, 1, 1, 13, 8, tzinfo=timezone.utc)
    row = dict(clock=[t.isoformat(), t.replace(microsecond=1).isoformat()])
    one = dict(xy=(3000, 4411), at=t.timestamp() - 360)
    two = dict(one, xy=(3000, 4412))
    assert evaluate.filter_points(row, [one, two]) == [one]


class Registry:
    def locate(self, p):
        return dict(p, uid=p.get("uid", "x"), status="within_dates")


def test_many_points_in_one_group_are_not_multiple_hits_and_fixed_overlap_preserved():
    def point(x, kind=0, uid="x"):
        return dict(xy=(x, 4500), kind=kind, confidence=50, uid=uid)

    items = [
        point(3001),
        point(3001),
        point(3002, uid="y"),
        point(3001, 2),
        point(3005),
    ]
    row = dict(
        original=[(3001, 4500)],
        streaks=[],
        primary=[],
        extra=[(3005, 4500)],
        valid=100,
        fallback=0,
        recurring=0,
    )
    area = evaluate.score_area(row, items, Registry(), source.data.AREA)
    assert area["polar"] == 3 and area["conflicts"] == 1
    assert area["metrics"]["baseline"]["matched"] == 1
    assert area["metrics"]["more"]["fixed"] == 1
    assert area["metrics"]["more"]["eligible"] == 1
    assert Counter(p["status"] for p in area["parts"]) == {
        "mixed": 1,
        "within_dates": 1,
    }
    with pytest.raises(ValueError, match="Repeated"):
        evaluate.score_area(
            dict(row, extra=row["original"]), items, Registry(), source.data.AREA
        )


def test_mismatched_season_and_input_before_scores_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="season"):
        agency.entry("nsw", dict(FireYear=201920), season=2023)
    with pytest.raises(FileNotFoundError):
        evaluate.sealed(tmp_path, [])


def test_empty_queue_included_and_same_event_across_days_counted_once():
    empty = dict(
        original=[],
        primary=[],
        streaks=[],
        extra=[],
        valid=200,
        fallback=0,
        recurring=0,
    )
    refs = [dict(xy=(3001, 4511), kind=0, confidence=31)]
    result = evaluate.score_area(
        dict(empty, extra=[(3001, 4511)]), refs, Registry(), source.data.AREA
    )
    water = evaluate.score_area(empty, refs, Registry(), source.data.WATER)
    rows = [dict(area=result, ocean=water, outside=0, missing=[]) for _ in range(2)]
    stats = evaluate.summarize(rows + [dict(missing=["band"])])
    assert (stats["planned"], stats["processed"]) == (3, 2)
    assert stats["area"]["empty"] == 2
    assert stats["area"]["gained_ids"] == 1
    assert stats["area"]["methods"]["more"]["matched"] == 2


def test_short_runs_visible_without_creating_an_additional_cluster():
    p = dict(xy=(3001, 4511), kind=0, confidence=50)
    earlier = dict(p, xy=(3002, 4511))
    r = dict(
        original=[],
        primary=[p["xy"], earlier["xy"]],
        streaks=[3, 1],
        extra=[],
        valid=300,
        fallback=0,
        recurring=0,
    )
    area = evaluate.score_area(r, [p, earlier], Registry(), source.data.AREA)
    assert (area["continuous"], area["early_exact"]) == (1, 1)
    assert area["change"]["early"] == dict(gain=0, loss=0)


ARCHIVE = os.getenv("GA_FIRE_H09_BUDGET")
REPORT = "275354e4d35bfb520bf74a961550e98f2cd2ca2ee199e7267fb65b3bdcfaea7c"


@pytest.mark.skipif(not ARCHIVE, reason="Private cross-season archive required")
def test_cross_season_frozen_ledger_and_original_archive():
    root = Path(ARCHIVE)
    assert (
        source.digest(
            (
                Path(__file__).resolve().parents[1]
                / "docs"
                / "FIRE_H09_BUDGET_PROTOCOL.md"
            ).read_bytes()
        )
        == source.PLAN
    )
    scenes = source.manifest(root)
    assert source.draw(source.catalog(root)) == scenes
    sealed = evaluate.sealed(root, scenes)
    pins = source.verified_json(root / "segments.json", source.SOURCES)
    assert set(pins) == set(source.required(scenes)) and len(pins) == 300
    for name, key in pins.items():
        assert source.digest((root / "hsd" / name).read_bytes()) == key
    assert len(sealed) == 50
    assert sum(len(row["missing"]) for row in sealed.values()) == 6
    report = source.verified_json(root / "evaluation.json", REPORT)
    assert report["predictions"] == predict.PREDICTIONS
    assert report["states"] == evaluate.states.PIN and report["conflicts"] == 2
    assert all(
        row["missing"] == sealed[row["key"]]["missing"] for row in report["rows"]
    )
    for label in ("positive", "fixed"):
        assert report["summary"][label] == evaluate.summarize(
            [r for r in report["rows"] if r[label]]
        )
    positive = report["summary"]["positive"]
    assert (positive["planned"], positive["processed"]) == (38, 36)
    area = positive["area"]
    assert [area["methods"][k]["matched"] for k in evaluate.METHODS] == [
        4,
        23,
        36,
        38,
        4,
    ]
    assert area["ids"] == 2 and area["methods"]["more"]["ids"] == 0
    fixed = report["summary"]["fixed"]["area"]
    assert (
        fixed["sessions"],
        fixed["counts"]["responses"],
        fixed["counts"]["extra"],
    ) == (12, 5, 6)


@pytest.mark.skipif(
    not ARCHIVE, reason="Needs original H09 files for independent workbench decoder"
)
def test_recheck_registered_points_and_drop_only_flagged_pairs():
    from generic_agents.fire_hsd import thermal_sample, SolarInterference
    from generic_agents.fire_thermal import assess_series

    root = Path(ARCHIVE)
    report = source.verified_json(root / "evaluation.json", REPORT)
    ref = source.catalog(root)
    cases = []
    for scene in report["rows"]:
        key = scene["key"]
        if scene["missing"]:
            rows = [
                p
                for p in ref[key]
                if p["kind"] == 0 and p["confidence"] >= 30 and source.inside(p["xy"])
            ]
        else:
            rows = [
                p
                for item in scene["area"]["parts"]
                if item["status"] == "within_dates"
                for p in item["raw"]
            ]
        for p in rows:
            inputs = []
            for t in source.slots(key):
                names = [source.segment(t, b)[0] for b in (7, 13)]
                blobs = [(root / "hsd" / name).read_bytes() for name in names]

                def read_pair():
                    return thermal_sample(*blobs, t, "Himawari-9", p["lat"], p["lon"])

                if set(names).intersection(scene["missing"]):
                    with pytest.raises(SolarInterference):
                        read_pair()
                    continue
                sample = read_pair()
                assert list(sample.pixel) == list(p["xy"])
                inputs.append(sample)
            frames = assess_series(inputs)
            assert abs(inputs[-1].observed_at.timestamp() - p["at"]) <= 360
            assert frames[-1]["quality"] == "usable" and frames[-1]["anomaly"] is False
            cases.append((len(frames), frames[-1]["bt07_k"], frames[-1]["delta_k"]))
    assert cases == [
        (3, 287.081, 0.719),
        (3, 284.589, 1.769),
        (1, 289.256, 2.278),
        (2, 290.799, 3.265),
        (2, 290.799, 3.265),
    ]
