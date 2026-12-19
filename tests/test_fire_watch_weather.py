"""Clock, site, units, gaps and matched controls for the offline weather comparison."""
from datetime import datetime, timezone

from scripts.fire_watch_weather import parse, at, weather, compare


def test_causal_samples_reject_conflicting_units_station_and_future():
    def packet(t, field, site="LP-WXT520", ch="0R1"):
        return f"host\tHPWREN:{site}:{ch}:4:0\t{t}\t{ch},{field}\n".encode()

    raw = b"".join([packet(98, "Sm=1.7M"), packet(99, "Sm=15M", "OM-WXT536"),
                    packet(102, "Sm=9M"), packet(103, "Sm=3K"), packet(104, "Sm=9M,Sm=10M"),
                    packet(105, "Sm=9M"), packet(105, "Sm=8M"), packet(106, "Sm=nanM")])
    stream = parse(raw, "LP-WXT520", "0R1", "4")
    assert at(stream, 100, "0R1") == (1.7, 2)
    assert at(stream, 102, "0R1") == (9, 0)
    for t in (97, 103, 104, 105, 106):
        assert at(stream, t, "0R1") is None
    assert at(([1], {1: 5}), 7, "0R1") is None
    assert at(([1], {1: 5}), 22, "0R2") is None


def test_archive_day_uses_pacific_date_and_never_borrows_another_sensor():
    stamp = int(datetime(2019, 7, 29, 0, 57, tzinfo=timezone.utc).timestamp())
    streams = {("20190728", "LP-WXT520"): {"0R1": ([stamp], {stamp: 1}),
                                            "0R2": ([stamp-8], {stamp-8: 16})}}
    assert weather(streams, dict(site="lp", stamp=stamp))["elevated"]
    for name in ("om", "bm", "unknown"):
        assert weather(streams, dict(site=name, stamp=stamp)) is None
    assert weather(streams, dict(site="lp", stamp=stamp+6)) is None


def test_comparison_needs_annotated_onset_and_ten_minute_control():
    before = dict(t=-600, stamp=600, group="a", alarm=False, weather={"elevated": True},
                  box_status="pre_onset")
    first = dict(before, t=0, stamp=1200, box_status="annotated")
    assert compare([before, first])["both"] == 1
    for change in [dict(stamp=1201), dict(group="b"), dict(box_status="missing_annotation"), dict(weather=None)]:
        assert compare([before, dict(first, **change)])["count"] == 0
