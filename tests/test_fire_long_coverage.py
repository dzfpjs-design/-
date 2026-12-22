"""Counter contracts using modeled clocks. No claims about measured service uptime."""
from datetime import datetime, timedelta, timezone
import json

from generic_agents import fire_watch_coverage as coverage, fire_watch_history as history
from generic_agents.fire_media_clock import Capture, Timeline, UNKNOWN


MIDNIGHT = datetime(2026, 1, 1, 16, tzinfo=timezone.utc)  # 2 January, China
CLEAR = dict(visibility='detail', view_stable=True)


def _open(at, activation=1):
    row = dict(continuous=True, activation=activation, started_at=at.isoformat())
    row['coverage'] = coverage.begin(row, at)
    return row


def _read(row, start, indices, *, interval=250_000, tick=None, changes=None, missing=()):
    """One uninterrupted decoder and one receipt, committed in five-frame batches."""
    read, timeline, window = coverage.ContinuousRead(), Timeline(), {}
    clock_step = interval if tick is None else tick
    changes = changes or {}
    for pos in range(0, len(indices), 5):
        batch = Capture()
        for n in indices[pos:pos+5]:
            batch.append((start + timedelta(microseconds=n*interval), str(n).encode()))
            batch.media.append((UNKNOWN if n in missing else n*clock_step, n+1))
        for section in timeline.sections(batch):
            timeline.before(section, window)
            results = [{**CLEAR, **changes.get(i-1, {})} for _, i in section.media]
            timeline.after(section, results, window)
            row['coverage'] = read.record(row, section, results)
    return timeline.data


def _report(row, at):
    # Only the on-disk counters survive a reload. No in-memory last frame.
    report = coverage.summary(json.loads(json.dumps(row)), at, history=True)
    for day in report['days']:
        assert day['elapsed_ms'] == sum(day[field] for field in (
            'clear_ms', 'unverified_ms', 'limited_ms', 'frozen_ms', 'gap_ms'))
    return report


def test_single_twenty_minute_read_has_no_artificial_minute_gaps_and_splits_subsecond_midnight():
    start = MIDNIGHT - timedelta(minutes=10, milliseconds=125)
    row = _open(start)
    capture = _read(row, start, range(4801))
    assert capture['samples'] == 4801 and not (capture['resets'] or capture['gaps'] or capture['missing'])
    end = start + timedelta(minutes=20)
    report = _report(row, end)
    today, yesterday = report['days']
    assert (today['date'], today['clear_ms']) == ('2026-01-02', 599_875)
    assert (yesterday['date'], yesterday['clear_ms']) == ('2026-01-01', 600_125)
    assert today == coverage.summary(row, end)['today']
    assert today['gap_ms'] == yesterday['gap_ms'] == 0
    assert sum(day['clear_ms'] for day in report['days']) == 1_200_000


def test_new_receipt_and_reconnect_cannot_bridge_a_pair_or_replay_credit():
    row = _open(MIDNIGHT)
    _read(row, MIDNIGHT, range(2401))
    # The source clock and ordinal look continuous but the receipt changed.
    _read(row, MIDNIGHT, range(2401, 3601))
    # Following a disconnect the camera restarts its clock and frame numbers.
    reconnect = MIDNIGHT + timedelta(seconds=901, milliseconds=500)
    _read(row, reconnect, range(401))
    end = reconnect + timedelta(seconds=100)
    before = _report(row, end)
    day = before['today']
    assert day['elapsed_ms'] == 1_001_500
    assert day['clear_ms'] == 999_750 and day['gap_ms'] == 1_750
    _read(row, MIDNIGHT, range(2401))
    assert _report(row, end) == before


def test_committed_frames_gaps_and_degraded_analysis_have_separate_durations():
    row = _open(MIDNIGHT)
    samples = [i for i in range(4001) if not 3040 <= i < 3056]
    capture = _read(row, MIDNIGHT, samples, missing={1200}, changes={
        240: dict(signal_missing=True),
        480: dict(observation_issue='frozen'),
        720: dict(observation_issue='auxiliary_unavailable', secondary_score=None),
    })
    assert capture['samples'] == 3985 and capture['gaps'] == capture['missing'] == 1
    day = _report(row, MIDNIGHT+timedelta(seconds=1007, milliseconds=200))['today']
    # Each degraded frame disqualifies both 250 ms intervals touching it.
    assert day['limited_ms'] == day['frozen_ms'] == 500
    assert day['unverified_ms'] == 1_000
    # No credit for the 4.25 s jump or 7.2 s after the last committed sample.
    assert day['gap_ms'] == 11_450
    assert day['clear_ms'] == 993_750


def test_drift_is_not_forgotten_by_successful_batches_or_minute_boundaries():
    row = _open(MIDNIGHT)
    _read(row, MIDNIGHT, range(5401), interval=1_000_000, tick=999_900)
    day = _report(row, MIDNIGHT + timedelta(minutes=90))['today']
    # Every jump is small. At 5,001 s cumulative drift exceeds half a second.
    assert day['clear_ms'] == 5_000_000 and day['unverified_ms'] == 400_000
    assert day['gap_ms'] == 0


def test_a_stop_splits_receipts_and_a_perfect_watch_can_cover_just_one_hour_of_a_day():
    first = _open(MIDNIGHT)
    _read(first, MIDNIGHT, range(1801), interval=1_000_000)
    stop = MIDNIGHT + timedelta(minutes=30)
    closed = _report(first, stop)
    resume = MIDNIGHT + timedelta(hours=23, minutes=30)
    receipt = dict(coverage=closed, activation=first['activation'], started_at=first['started_at'])
    previous, _ = history._period(receipt, resume, MIDNIGHT)
    second = _open(resume, activation=3)
    _read(second, resume, range(1801), interval=1_000_000)
    active = _report(second, MIDNIGHT + timedelta(days=1))
    _, day = history._daily(dict(active, previous=[previous]))
    assert day['date'] == '2026-01-02' and day['periods'] == 2
    assert day['elapsed_ms'] == day['clear_ms'] == 3_600_000
    assert day['pause_ms'] == 82_800_000 and day['gap_ms'] == 0
    assert 24*day['clear_ms'] == day['elapsed_ms'] + day['pause_ms']


def test_unverified_time_has_one_cause_per_interval_not_one_per_frame():
    from generic_agents.fire_watch_coverage import ContinuousRead
    from tests.test_fire_watch_coverage import add, chunk, opened, EPOCH, DETAIL
    read = ContinuousRead()
    data = add(opened(), chunk(EPOCH,[0,250,500,750,1000,1250,1500],
                              ticks=[0,250000,500000,UNKNOWN,1000000,1250000,2200000]),
               [DETAIL,dict(visibility='detail',view_check='checking'),DETAIL,DETAIL,DETAIL,
                dict(DETAIL,comparison_failed=True),dict(DETAIL,comparison_failed=True)], read=read)
    assert read.unverified_ms == dict(unconfirmed=500,untimed=500,analysis=250,clock=250)
    assert sum(read.unverified_ms.values()) == sum(bucket[3] for bucket in data['coverage']['totals'].values())
    read.reset()
    assert read.unverified_ms == {}
