"""Independent polar projection, read-only HSD replay and artifact integrity."""
from datetime import datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from scripts import fire_h09_context as study


NIGHT, DAY = "2024-12-25", "2025-12-16"
EXPECTED = {
    "sources": study.SOURCE_SHA,
    "reference": study.REFERENCE_SHA,
    "boundary": "e808c6a35175ab786c35bdbee2a2efbb7dfa3c7d1b3b6e72b7055c90dffc4c9e",
    "profiles": "b9db9c7bf08f5ddbe8030e2efc3dbfe803586f2235f75bd774e57df80ae32918",
    "assessment": "537d2495a155d794819c726ec211399ad111bb4725c3288c1c408b8babc0c6c2",
}


def test_row_clock_picks_one_frame_and_requires_both_bands_inside_six_minutes():
    earlier, later = study.slots(NIGHT)[:2]
    times = [later, earlier]
    at = earlier + timedelta(minutes=13)
    clock = {(t, band): [t + timedelta(minutes=m) for m in (7, 8, 9)]
             for t in times for band in (7, 13)}
    assert study.nearest(times, clock, 4401, at)[0] == later
    assert study.nearest(times, clock, 4402, at)[0] == earlier  # exact tie
    assert study.nearest(times, clock, 4403, at)[0] == earlier
    assert study.nearest([earlier], clock, 4401, at)[0] == earlier
    clock[earlier, 13][0] -= timedelta(microseconds=1)
    assert study.nearest([earlier], clock, 4401, at) is None
    clock[earlier, 13][0] -= timedelta(seconds=60)
    with pytest.raises(ValueError, match="Incoherent"):
        study.nearest([earlier], clock, 4401, at)


def test_same_cell_votes_once_without_borrowing_neighbors_or_uncertain_cells():
    t = study.slots(NIGHT)[1]
    stamp = t.isoformat()
    clock = (t + timedelta(minutes=8)).isoformat()
    refs = [dict(x=x, y=4600, at=clock, b07=clock, b13=clock, slot=stamp, platform=platform, frp=5.)
            for x, platform in ((2825, "N"), (2825, "Aqua"), (2826, "N"), (2827, "N"))]
    history = [dict(x=x, y=4600, slot=stamp, role="polar", observed_at=clock, b13_at=clock, margins=None,
                    quality="usable" if value is not None else "suspect", anomaly=value,
                    persistent=False, neighbor_positive=[[2826, 4600]] if x == 2825 else [])
               for x, value in ((2825, False), (2826, True), (2827, None))]
    edges = [dict(near_edge=True)] * len(refs)
    observed = study.assess(NIGHT, refs, edges, history)
    assert observed["summary"] == dict(n=3, no_signal=1, unresolved=1, positive=1, persistent=0)
    assert observed["dual_same_frame"] == 1
    first = observed["matches"][0]
    assert first["n_polar"] == 2 and first["adjacent"] and first["anomaly"] is False
    refs[0]["b13"] = stamp
    with pytest.raises(ValueError, match="times changed"):
        study.assess(NIGHT, refs, edges, history)


def test_offsets_exclude_all_same_day_polar_records_and_their_neighbors():
    center = (1684, 4453)
    lat, lon = study.hs._coordinates(*center)
    x, y = study.hs._pixel(lat, lon + .3)
    assert (x, y) in study.offsets(DAY, [center], set())
    assert (x, y) not in study.offsets(DAY, [center], {(x-1, y)})
    assert study.rim_m(*center, lat, lon) > 500
    assert study.rim_m(*center, *study.hs._coordinates(center[0] + .499, center[1])) < 10


def test_missing_or_changed_inputs_fail_before_publication(tmp_path):
    source, output = tmp_path / "raw", tmp_path / "check"
    source.mkdir()
    path = study.path_for(source, study.slots(NIGHT)[0], 7)
    with pytest.raises(FileNotFoundError):
        study.run(source, output)
    path.write_bytes(b"original")
    with pytest.raises(FileNotFoundError):
        study.run(source, output)
    meta = path.with_name(path.name + ".json")
    meta.write_text(json.dumps({"sha256": sha256(b"original").hexdigest()}))
    source_map = {}
    assert study.checked(path, source_map) == b"original"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        study.run(source, output)
    meta.write_text(json.dumps({"sha256": sha256(b"changed").hexdigest()}))
    with pytest.raises(ValueError, match="changed since projection"):
        study.checked(path, source_map)
    with pytest.raises(ValueError, match="Unexpected sources"):
        study.prepare({}, "sources", source_map, study.SOURCE_SHA)
    assert not output.exists()


def test_replay_keeps_identical_files_repairs_absence_and_refuses_different_bytes(tmp_path):
    documents = {"reference.json": b"1", "profiles.json": b"2"}
    first, second = (tmp_path / name for name in documents)
    study.publish(tmp_path, documents)
    os.utime(first, (1, 1))
    study.publish(tmp_path, documents)
    second.unlink()
    study.publish(tmp_path, documents)
    assert first.stat().st_mtime == 1 and second.read_bytes() == b"2"
    first.unlink()
    second.write_bytes(b"other")
    with pytest.raises(FileExistsError, match="profiles.json"):
        study.publish(tmp_path, documents)
    assert not first.exists() and second.read_bytes() == b"other"


@pytest.mark.skipif(not os.getenv("GA_H09_ARCHIVE"), reason="Requires reviewed H09 and FIRMS archive")
def test_archived_two_days_match_every_pinned_point_and_clock(tmp_path, monkeypatch):
    archive = Path(os.environ["GA_H09_ARCHIVE"])
    monkeypatch.setattr(study.hs, "_expand", lru_cache(2)(study.hs._expand))
    assert study.run(archive, tmp_path) == EXPECTED["assessment"]

    def read(name):
        data = (tmp_path / (name + ".json")).read_bytes()
        assert sha256(data).hexdigest() == EXPECTED[name]
        return json.loads(data)

    assert len(read("sources")) == 24
    refs, edges, rows = read("reference"), read("boundary"), read("profiles")
    results = read("assessment")["days"]
    assert set(results) == set(refs) == set(edges) == set(rows) == {NIGHT, DAY}
    for day, total, cells, hit, missed, unresolved in (
            (NIGHT, 662, 57, 39, 46, 1), (DAY, 116, 20, 8, 13, 4)):
        points = refs[day]["points"]
        assert len(points) == total
        assert len({(p["file"], p["line"]) for p in points}) == total
        for p, edge in zip(points, edges[day], strict=True):
            assert p["day"] == day == p["slot"][:10] == p["at"][:10]
            assert (p["file"], p["line"]) == (edge["file"], edge["line"])
            assert (p["x"], p["y"]) == study.hs._pixel(p["lat"], p["lon"])
            dt = datetime.fromisoformat
            assert (dt(p["b07"]) - dt(p["at"])).total_seconds() == p["difference_s"]
            assert max(abs(dt(p[k]) - dt(p["at"])) for k in ("b07", "b13")) <= timedelta(minutes=5)
        score = results[day]
        assert score["day_cells"] == cells and score["dual_same_frame"] == 0
        assert score["windows_s"]["60"]["n"] == 0
        assert score["windows_s"]["300"] == score["windows_s"]["360"] == score["summary"]
        assert score["summary"]["positive"] == hit and score["summary"]["no_signal"] == missed
        assert score["summary"]["unresolved"] == unresolved
        assert score["offsets"]["no_signal"] == cells * len(study.slots(day))
    weak = [row for row in rows[NIGHT] if (row["x"], row["y"]) == (2825, 4600)]
    assert len(weak) == 6 and all(r["margins"]["failed"] == ["bt07"] for r in weak)
