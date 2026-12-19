"""Clock, spatial, agency and replay controls. No downloads or live tasks."""

import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.fire_occurrence import classify, interval, parse_point, summary
from scripts.fire_occurrence_source import digest, features, publish, verified_json
from scripts.fire_occurrence_views import (
    audit,
    compatible,
    direction,
    intersection_angle,
    local_times,
)

CAM = dict(match="published_view", latitude=34.0, longitude=-118.0, azimuth_deg=0, horizontal_view_deg=90)
SAMPLE = dict(lat=34.0, lon=-118.0)
FIRST = dict(
    start=30,
    end=3000,
    initial=SAMPLE,
    mapped=SAMPLE,
    parent=None,
    reported_end=3000,
    initial_gap=0,
    mapped_gap=0,
)


def pixel(t, **attributes):
    item = dict(t=t, lat=34.0, lon=-118.0, scan=0.4, track=0.4, kind="0", quality=True, satellite="N")
    return dict(item, **attributes)


def day(iso, clock):
    dt = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)
    return dict(
        discovery_date=dt.timestamp() * 1000,
        fire_year=dt.year,
        discovery_doy=dt.timetuple().tm_yday,
        discovery_time=clock,
    )


class OccurrenceTest(TestCase):
    def test_unknown_and_repeated_hour_not_inferred(self):
        self.assertEqual([], local_times(day("2023-01-01", None)))
        self.assertEqual([], local_times(day("2023-03-12", "0211")))
        left, right = local_times(day("2023-11-05", "0130"))
        self.assertEqual(3600, right - left)
        self.assertEqual([1559167500], local_times(day("2019-05-29", "1505")))
        for change in (dict(discovery_time="2360"), dict(discovery_doy=180)):
            with self.assertRaises(ValueError):
                local_times(dict(day("2019-05-29", "1101"), **change))

    def test_two_hour_partial_and_missing_times_prevent_exclusivity(self):
        t = 1559167500
        view = dict(
            group="ref",
            onset=t + 30,
            fire="20190529_LAKE",
            status="consistent",
            linked="id",
            potential=[{"candidate": True}],
        )
        agency = {
            "id": dict(
                FireDiscoveryDateTime=t * 1000,
                InitialLatitude=34.05,
                InitialLongitude=-118.0,
                mapLatitude=34.05,
                mapLongitude=-118.0,
            )
        }
        ref = dict(
            fpa_id="first",
            seconds=[t],
            latitude=34.05,
            longitude=-118.0,
            fire_name="LAKE",
            complex_name=None,
            ics_209_plus_complex_join_id=None,
        )
        days = {(2019, 149): [ref]}
        self.assertTrue(audit(view, CAM, days, agency)["exclusive_hint"])
        for times in ([t - 7200], [t + 7200], [], [t, t + 3600]):
            days[(2019, 149)] = [ref, dict(ref, fpa_id="other", seconds=times)]
            result = audit(view, CAM, days, agency)
            self.assertEqual("time_uncertain", result["state"])
            self.assertFalse(result["exclusive_hint"])
        self.assertIsNone(compatible(dict(onset=1760000000), CAM, days))

    def test_known_azimuth_wrap_and_degenerate_pair(self):
        self.assertAlmostEqual(350, direction(dict(CAM, azimuth_deg=350), [0.4, 0.2, 0.6, 0.8]))
        self.assertAlmostEqual(0, intersection_angle(15, 195))
        self.assertAlmostEqual(1.26, intersection_angle(210.59, 31.85))
        self.assertAlmostEqual(2, intersection_angle(359, 1))
        for box in ([0, 0.1, 2, 0.4], [0.1, 0.2, 0.1, 0.5], [0.1, 0.1, float("nan"), 0.4]):
            with self.assertRaises(ValueError):
                direction(CAM, box)

    def test_end_is_earliest_and_invalid_dates_block(self):
        record = dict(fire_id="CA1", irwinid="IR", ig_date=20240101, fire_type="Wildfire")
        agency = dict(
            IrwinID="{ir}",
            POOState="US-CA",
            IncidentTypeCategory="WF",
            IsValid=1,
            FireDiscoveryDateTime=1704067200000,
            ContainmentDateTime=1704067800000,
            ControlDateTime=1704068000000,
            FireOutDateTime=None,
        )
        scene = dict(frames=[dict(utc="2023-12-15T12:00:00Z"), dict(utc="2024-01-19T12:00:00Z")])
        self.assertEqual(interval(record, agency, scene)["end"], 1704067800)
        missing = dict(agency, ControlDateTime=None, ContainmentDateTime=None)
        value = interval(record, missing, scene)
        self.assertEqual(604800, value["end"] - value["start"])
        self.assertIsNone(value["reported_end"])
        for bad in (
            dict(FireOutDateTime=1),
            dict(IrwinID="other"),
            dict(POOState="US-TX"),
            dict(IncidentTypeCategory="RX"),
            dict(IsValid=0),
        ):
            with self.assertRaises(ValueError):
                interval(record, dict(agency, **bad), scene)

    def test_partial_minutes_never_become_immediate_support(self):
        row = classify(FIRST, [pixel(0), pixel(900), pixel(3000)])
        self.assertEqual([900], [p["t"] for p in row["points"]])
        self.assertFalse(row["onset_supported"])
        self.assertEqual(0, row["advisory"]["initial"])
        self.assertEqual(1, classify(FIRST, [pixel(840)])["advisory"]["initial"])
        self.assertEqual(1, classify(dict(FIRST, start=60), [pixel(900)])["advisory"]["initial"])

    def test_missing_location_and_later_location_never_overwrite_initial(self):
        for p in (None, dict(lat=35, lon=-118)):
            result = classify(dict(FIRST, initial=p), [pixel(60), pixel(120), pixel(1200)])
            self.assertEqual(dict(initial=0, mapped=2, missing=0), result["advisory"])
            self.assertEqual(p, result["initial"])

    def test_fixed_and_low_quality_rows_are_scoped_to_window(self):
        row = classify(FIRST, [pixel(0, kind="2"), pixel(120, kind="2"), pixel(180, quality=False)])
        self.assertEqual((1, 1, 1, 0), (row["pre"], row["fixed"], row["low"], len(row["points"])))
        self.assertEqual(1, summary([row])["all"]["static"])
        self.assertEqual(0, summary([row])["all"]["with_heat"])

    def test_lookback_is_separate_and_never_adds_an_event(self):
        case = dict(FIRST, start=930)
        row = classify(case, [pixel(0), pixel(60), pixel(180, kind="2"), pixel(900)])
        self.assertEqual([60], [p["t"] for p in row["prior"]])
        self.assertEqual(1, row["prior_advisory"]["initial"])
        self.assertEqual(0, row["advisory"]["initial"])
        self.assertFalse(row["onset_supported"])
        self.assertEqual(0, summary([row])["all"]["with_heat"])

    def test_distinct_overpasses_and_parent_not_extra_events(self):
        row = classify(FIRST, [pixel(120), pixel(120, satellite="Aqua"), pixel(120, lon=-118.001)])
        groups = summary([row, dict(row, parent="A")])
        self.assertEqual(1, groups["no_complex"]["total"])
        self.assertEqual(1, groups["no_complex"]["both"])
        self.assertEqual(3, groups["no_complex"]["pixels"])
        with self.assertRaises(ValueError):
            classify(FIRST, [pixel(120), pixel(120)])

    def test_products_not_interchangeable(self):
        row = "34,-118,300,.5,.3,2024-04-01,0400,N,VIIRS,n,2,280,2.3,D,0".split(",")
        self.assertTrue(parse_point(row, "2024", True)["quality"])
        row[9] = "l"
        self.assertFalse(parse_point(row, "2024", True)["quality"])
        for wrong in [("2024", False), ("2023", True)]:
            with self.assertRaises(ValueError):
                parse_point(row, *wrong)
        row[0] = "nan"
        with self.assertRaises(ValueError):
            parse_point(row, "2024", True)

    def test_archive_tampering_and_truncation_fail_closed(self):
        for raw in [
            dict(error={}),
            dict(features=[], exceededTransferLimit=True),
            dict(features=[dict(attributes={})]),
        ]:
            with self.assertRaises(ValueError):
                features(json.dumps(raw), "id")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sealed.json"
            publish(path, [1])
            freeze = digest(path.read_bytes())
            publish(path, [1])
            with self.assertRaises(ValueError):
                publish(path, [2])
            path.write_bytes(b"[2]")
            with self.assertRaises(ValueError):
                verified_json(path, freeze)
