"""Continuous monitoring exposure, including uncovered wall time, not uptime."""
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_watch_coverage as coverage, industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture, Timeline, UNKNOWN
from generic_agents.models import Audit, now
from tests.test_fire_continuous_watch import picture, start
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok

EPOCH = datetime(2025, 3, 3, 15, 59, 59, 500000, tzinfo=timezone.utc)
DETAIL = dict(visibility="detail", view_stable=True)


def opened(at=EPOCH):
    data = dict(continuous=True, started_at=at.isoformat(), activation=3)
    data["coverage"] = coverage.begin(data, at)
    return data


def chunk(at, offsets, *, ticks=None, photos=None):
    batch = Capture()
    for i, ms in enumerate(offsets):
        batch.append((at + timedelta(milliseconds=ms), photos[i] if photos else str(ms).encode()))
        batch.media.append((ticks[i] if ticks else ms*1000, ms+1))
    return batch


def add(data, batch, results=None, *, read=None, clock=None):
    (clock or Timeline()).before(batch, {})
    before = json.dumps(data)
    result = (read or coverage.ContinuousRead()).record(data, batch, results or [DETAIL]*len(batch))
    assert json.dumps(data) == before
    return {**data, "coverage": json.loads(json.dumps(result))}


def test_measure_committed_pairs_without_double_counting_and_split_at_beijing_midnight():
    data = opened()
    read, clock = coverage.ContinuousRead(), Timeline()
    first = add(data, chunk(EPOCH, [0, 250]), read=read, clock=clock)
    second = add(first, chunk(EPOCH, [750, 1000]), read=read, clock=clock)
    # A delayed or repeated segment must not add exposure for its overlap.
    same = add(second, chunk(EPOCH, [0, 250, 750, 1000]))
    assert same == second
    later = add(same, chunk(EPOCH, [1300, 1600]))
    full = coverage.summary(later, EPOCH + timedelta(seconds=2), history=True)
    today, yesterday = full["days"]
    assert (today["date"], yesterday["date"]) == ("2025-03-04", "2025-03-03")
    assert full["today"] == today
    assert (today["elapsed_ms"], today["clear_ms"], today["gap_ms"]) == (1500, 800, 700)
    assert (yesterday["elapsed_ms"], yesterday["clear_ms"], yesterday["gap_ms"]) == (500, 500, 0)
    assert coverage.summary(later, EPOCH) is None


@pytest.mark.parametrize("change,category", [
    (dict(visibility="limited"), "limited_ms"), (dict(signal_missing=True), "limited_ms"),
    (dict(observation_issue="frozen"), "frozen_ms"), (dict(visibility="unknown"), "unverified_ms"),
    (dict(view_changed=True), "unverified_ms"), (dict(observation_issue="stale"), "unverified_ms"),
    (dict(comparison_failed=True), "unverified_ms"), (dict(adjacent=True), "unverified_ms"),
    (dict(view_stable=None), "unverified_ms"), (dict(view_stable=1), "unverified_ms"),
    (dict(view_check="transition"), "unverified_ms"),
])
def test_quality_at_either_end_disqualifies_both_intervals(change, category):
    data = add(opened(), chunk(EPOCH, [0, 200, 400]), [DETAIL, {**DETAIL, **change}, DETAIL])
    row = coverage.summary(data, EPOCH + timedelta(milliseconds=410))["today"]
    assert row["clear_ms"] == 0 and row[category] == 400 and row["gap_ms"] == 10


def test_a_clear_but_unmatched_photo_cannot_supply_either_interval():
    at = EPOCH + timedelta(hours=1)
    data = add(opened(at), chunk(at, [0,200,400,600]), [DETAIL, dict(visibility='detail'), DETAIL, DETAIL])
    today = coverage.summary(data, at+timedelta(milliseconds=600))['today']
    assert (today['clear_ms'], today['unverified_ms']) == (200,400)


def test_coverage_excludes_jumps_unknown_pts_accumulated_drift_and_frozen_images():
    stamp = EPOCH + timedelta(hours=1)
    for ticks in ([UNKNOWN, UNKNOWN], [0, UNKNOWN], [5, 3], [5, 5], [0, 2000001], [0, 950000]):
        data = add(opened(stamp), chunk(stamp, [0, 300], ticks=ticks))
        assert coverage.summary(data, stamp + timedelta(seconds=1))["today"]["unverified_ms"] == 300
    data = add(opened(stamp), chunk(stamp, [0, 600, 1200, 1800], ticks=[0, 300000, 600000, 900000]))
    row = coverage.summary(data, stamp + timedelta(seconds=2))["today"]
    assert (row["clear_ms"], row["unverified_ms"], row["gap_ms"]) == (600, 1200, 200)
    data = add(opened(stamp), chunk(stamp, [0, 250, 3000], photos=[b"x", b"x", b"z"]))
    row = coverage.summary(data, stamp + timedelta(seconds=3))["today"]
    assert (row["clear_ms"], row["frozen_ms"], row["gap_ms"]) == (0, 250, 2750)


def test_one_full_month_with_lost_day_and_interrupted_reader():
    data = opened()
    for i in range(33):
        if i != 24:
            at = EPOCH + timedelta(days=i, hours=1)
            data = add(data, chunk(at, [0, 500, 750]))
    assert len(data["coverage"]["totals"]) == 30
    after = EPOCH + timedelta(days=33)
    rows = coverage.summary(data, after, history=True)["days"]
    assert len(rows) == 31 and rows[-1]["date"] == "2025-03-06"
    assert rows[8]["gap_ms"] == 86_400_000
    assert sum(r["clear_ms"] for r in rows) == 30 * 750
    for r in rows:
        assert sum(v for k, v in r.items() if k.endswith("_ms") and k != "elapsed_ms") == r["elapsed_ms"]
    assert coverage.summary(data, after + timedelta(days=40))["today"]["clear_ms"] == 0


def test_no_credit_before_instrumentation_after_change_or_from_invalid_history():
    data = opened()
    del data["coverage"]
    assert coverage.summary(data, EPOCH, history=True) is None
    updated = add(data, chunk(EPOCH, [30, 70]))
    assert coverage.summary(updated, EPOCH + timedelta(milliseconds=85))["today"]["elapsed_ms"] == 55
    bad = {**updated, "activation": 4}
    end = EPOCH + timedelta(seconds=5)
    assert coverage.summary(bad, end) is None
    day, = updated["coverage"]["totals"]
    for count in [-1, 41, True, "30"]:
        updated["coverage"]["totals"][day][0] = count
        assert coverage.summary(updated, end) is None


def sample_stream(client, station, monkeypatch, *, failure=False, pan=False):  # noqa: F811
    wid, current, change = start(client, station)
    endpoint = station[1] + "/video-watch"
    def read(gateway, channel, deadline, permit, submit):
        images = [picture(c)[0][1] for c in ("blue", "red", "green", "yellow", "cyan")]
        began = now()
        from time import sleep
        sleep(.31)
        submit(chunk(began, [0, 100, 200], photos=images))
        if failure:
            raise EOFError("Lost connection")
        submit(chunk(began, [225, 300], photos=images[3:]))

    def scores(batch, *args):
        flags = {226:dict(view_check='transition'),301:dict(view_changed=True)} if pan else {}
        return [dict(smoke_probability=.08, secondary_score=.05, follow_up=False,
                     category="insufficient", reason="画面正常", alarm=False,
                     visibility="limited" if n == 101 else "detail",
                     **flags.get(n,dict(view_stable=True))) for _, n in batch.media]

    monkeypatch.setattr(worker, "read_segment", read)
    monkeypatch.setattr(worker, "infer", scores)
    worker.watch_once(wid)
    engine().dispose()
    row = current()
    assert row["current"] and bool(row["issue"]) == failure
    assert "days" not in row["coverage"]
    query = endpoint + "?compact=true&coverage_for=" + row["grant_id"]
    return query, current, change


@pytest.mark.parametrize("failure", [False, True])
def test_durable_authorized_overview_after_capture_and_stop(client, station, monkeypatch, failure):  # noqa: F811
    assert station[2]()["coverage"] is None
    query, current, change = sample_stream(client, station, monkeypatch, failure=failure)
    assert current.staff.get(query).status_code == 403
    result = client.get(query)
    assert "no-store" in result.headers["Cache-Control"]
    report = _ok(result)["rows"][0]["coverage"]
    assert report["days"][0] == report["today"]
    assert sum(day["limited_ms"] for day in report["days"]) == 200
    assert sum(day["clear_ms"] for day in report["days"]) == (0 if failure else 100)
    assert "days" not in _ok(client.get(query.rsplit("=", 1)[0]+"=00000000-0000-0000-0000-000000000000"))["rows"][0]["coverage"]
    _ok(change("stop"))
    engine().dispose()
    assert _ok(client.get(query))["rows"][0]["coverage"] is None
    with Session(engine()) as db:
        rows = db.scalars(select(Audit).filter_by(workspace_id=station[0], action="industry.video.stop")).all()
        closed, = [r.data["coverage"] for r in rows if r.data.get("coverage")]
        assert closed["since"] == report["since"]
        assert sum(day["limited_ms"] for day in closed["days"]) == 200
    _ok(change("start"))
    assert current()["coverage"] is None


def test_view_transition_is_separate_from_a_lost_view_and_spans_midnight():
    read = coverage.ContinuousRead()
    events = [DETAIL,dict(view_check='transition'),dict(view_changed=True),
              dict(view_check='transition'),dict(view_check='unconfirmed'),DETAIL]
    data = add(opened(),chunk(EPOCH,[0,200,400,600,800,1000]),events,read=read)
    assert read.unverified_ms==dict(transition=200,view_changed=400,unconfirmed=400)
    end = EPOCH+timedelta(seconds=1)
    assert 'reasons' not in coverage.summary(data,end)['today']
    today,yesterday = coverage.summary(data,end,history=True)['days']
    assert yesterday['reasons']==dict(transition=200,view_changed=300)
    assert today['reasons']==dict(view_changed=100,unconfirmed=400)
    assert sum(today['reasons'].values())==today['unverified_ms']==500
    assert sum(yesterday['reasons'].values())==yesterday['unverified_ms']==500
    assert not today['clear_ms'] and not yesterday['clear_ms']
    assert add(data,chunk(EPOCH,[0,200,400]),events[:3])==data


@pytest.mark.parametrize('missing',[None,{'analysis':1},{'unexpected':300},{'cut':-5,'clock':305},
                                    {'checking':True,'unconfirmed':299},'invalid'])
def test_unavailable_breakdown_preserves_totals_and_does_not_invent_old_reasons(missing):
    data = add(opened(),chunk(EPOCH,[0,300]),[DETAIL,dict(view_changed=True)])
    day, = data['coverage']['totals']
    if missing is None:
        data['coverage'].pop('reasons')
    else:
        data['coverage']['reasons'][day]=missing
    end = EPOCH+timedelta(milliseconds=480)
    today = coverage.summary(data,end,history=True)['today']
    assert 'reasons' not in today and today['unverified_ms']==300
    data = add(data,chunk(EPOCH,[350,480]),[DETAIL,dict(view_check='transition')])
    current = coverage.summary(data,end,history=True)['today']
    assert current['reasons']==dict(legacy=300,transition=130)
    assert current['gap_ms']==50 and current['unverified_ms']==430
