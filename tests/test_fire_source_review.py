"""Clock boundaries, contradictions and the exact observations offered to a duty officer."""
from datetime import datetime, timedelta, timezone

import pytest

from generic_agents.fire_fusion import _flight_clock, alarm_report_time, combine, disagreement
from generic_agents.fire_source_review import channels


OPEN = datetime(2026,12,1,2,0,tzinfo=timezone.utc)


@pytest.mark.parametrize("reading", [None, {"peak_c":33, "pixels_80c":0}, {"peak_c":189.57, "pixels_80c":8187}])
def test_a_flight_negative_and_temperature_are_not_independent_verification(reading):
    images = {"thermal_reading": reading} if reading else {}
    flight = dict(aligned=True, period="intake", verdict="clear", images=images)
    result = combine([], [], flight, has_location=True)
    assert not result["sources"] and "不足以排除" in result["title"]
    card, = channels([], [], flight, result["sources"])
    assert card["tone"] == "check" and "覆盖异常位置" in card["guide"]
    moved, = channels([], [], dict(flight, aligned=False), [])
    assert moved["label"] == "航线待核"


def test_an_unresolved_recheck_does_not_present_an_earlier_clear_as_current():
    flight = dict(aligned=True, period="intake", verdict="alarm")
    records = [dict(findings={"field": v}) for v in ("clear", "unknown")]
    result = combine([], records, flight, has_location=True)
    assert result["conflict"] and "暂无法判明" in result["title"]
    field = channels([], records, flight, result["sources"])[-1]
    assert field["label"] == "无法判明" and len(field["reports"]) == 2


@pytest.mark.parametrize("kind", ["flight", "hotspot"])
def test_manual_negative_camera_report_disagrees_with_remote_lead(kind):
    flight = dict(aligned=True, period="intake", verdict="alarm") if kind=="flight" else None
    readings = [] if flight else [dict(context=dict(kind="thermal"), context_alert=True)]
    records = [dict(findings=dict(camera="clear", field="unknown"))]
    assert combine(readings, records, flight, has_location=True)["conflict"]
    assert not disagreement(readings, [dict(findings=dict(camera="unknown"))], flight)


@pytest.mark.parametrize("thermal_first", [True, False])
def test_satellite_alarm_and_persistent_hotspot_are_one_modality(thermal_first):
    readings = [dict(source="satellite", verdict="unknown", context=dict(kind="thermal"),
                     persistent=True, context_alert=True),
                dict(source="satellite", verdict="alarm")]
    if not thermal_first:
        readings.reverse()
    result = combine(readings, [], None, has_location=True)
    assert result["sources"] == ["卫星热异常"] and "多类" not in result["title"]
    card, = channels(readings, [], None, result["sources"])
    assert card["items"] == [0, 1] and card["label"] == "持续热异常"
    readings.append(dict(source="camera", verdict="alarm", coverage="inside"))
    result = combine(readings, [], None, has_location=True)
    assert len(result["sources"]) == 2 and "多类" in result["title"]


@pytest.mark.parametrize("seconds,period",[
    (-.01,"unverified"), (0,"intake"), (899.999999,"intake"),
    (900,"followup"), (1800,"followup"),
])
def test_late_report_preserves_review_but_has_no_contemporaneous_vote(seconds,period):
    at = (OPEN+timedelta(seconds=seconds)).astimezone(timezone(timedelta(hours=8))).isoformat()
    clock = _flight_clock(dict(at=at), [], OPEN)
    assert clock["period"]==period
    flight = dict(verdict="alarm",aligned=True,at=at,**clock)
    records = [dict(findings=dict(field="clear"))]
    result = combine([],records,flight,has_location=True)
    assert result["conflict"]
    assert ("无人机" in result["sources"])==(period=="intake")
    card = channels([],records,flight,result["sources"])[0]
    assert (card["tone"]=="support")==(period=="intake") and card["reports"][0]["at"]==at


def test_missing_or_inconsistent_earlier_receipt_cannot_retime_an_alarm():
    at = (OPEN+timedelta(minutes=34)).isoformat()
    prior = (OPEN+timedelta(seconds=30)).isoformat()
    data = dict(at=at,prior_at=prior,prior_alarm=True,prior_receipt="first",receipt="last")
    def observation(links,**change):
        return dict(verdict="clear",at=at,aligned=True,**_flight_clock(dict(data,**change),links,OPEN))
    both = ["first","last"]
    valid = observation(both)
    assert alarm_report_time(valid)==datetime.fromisoformat(prior)
    for row in (observation(["last"]),observation(both,prior_at=None),
                observation(both,prior_at="2026-12-01T02:01"),
                observation(both,prior_receipt="last"),observation(both,prior_at=(OPEN+timedelta(hours=1)).isoformat())):
        assert alarm_report_time(row) is None
        assert combine([], [dict(findings={"field":"clear"})],row,has_location=True)["conflict"]
    drone, = channels([],[],valid,[])
    assert [report["at"] for report in drone["reports"]]==[prior,at]


@pytest.mark.parametrize("findings",[
    [{"camera":"alarm"},{"field":"clear"}],
    [{"sensor":"clear"},{"field":"alarm"}],
    [{"camera":"clear"},{"camera":"alarm"}],
    [{"field":"alarm"},{"field":"clear"},{"field":"unknown"}],
    [{"sensor":"alarm"},{"satellite":"clear"}],
])
def test_human_reports_can_disagree_without_becoming_device_votes(findings):
    records = [dict(findings=f, note="hidden",actor_id="private",completed_at=OPEN.isoformat()) for f in findings]
    result = combine([],records,None,has_location=True)
    assert result["conflict"] and disagreement([],records,None)
    assert result["sources"]==[]
    parts = channels([],records,None,[])
    assert sum(len(c["reports"]) for c in parts)==len(findings)
    assert all(c["tone"]=="reported" for c in parts)
    assert "private" not in str(parts) and "hidden" not in str(parts)


def test_unavailable_observations_and_weather_remain_distinct_from_measurements():
    rows = [dict(source="camera",coverage="outside",verdict="alarm"),
            dict(source="sensor",metric="fire_weather",verdict="unknown",context=None),
            dict(source="satellite",verdict="unknown",context=dict(kind="thermal",anomaly=True),
                 context_scope="other_cell")]
    result = combine(rows,[],None,has_location=True)
    assert result["sources"]==[] and not result["conflict"]
    cards = {c["name"]:c for c in channels(rows,[],None,result["sources"])}
    assert cards["气象"]["label"]=="缺同期记录" and "烟感" not in cards
    assert cards["摄像头"]["label"]==cards["卫星"]["label"]=="未覆盖"
    assert cards["卫星"]["items"]==[2]
    assert combine([],[],None,has_location=True,renewed=True)["conflict"]
    assert not combine([], [dict(findings={"field":"unknown"})],None,has_location=True)["conflict"]
