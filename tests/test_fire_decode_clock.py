"""Local decoder time and complete receipt must survive the same authorized read."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import struct
from types import SimpleNamespace

import pytest

from generic_agents import fire_adjacent
from generic_agents.fire_media_clock import Capture, ReadPermit, Timeline, arrival_breaks


AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
PERMIT = ReadPermit(lambda: None, 110., AT, 100.)


def packet(number, tick, *, prior=False, marker=True):
    raw = b'\xff\xd8' + bytes([number]) + b'\xff\xd9'
    flag = 1 << 31 if prior else (1 << 30 if marker else 0)
    header = struct.pack('>qI', number*140000, number | flag)
    if flag:
        header += struct.pack('>q', tick)
    return header + struct.pack('>I', len(raw)) + raw


def deliver(monkeypatch, stream, pipe, now):
    monkeypatch.setattr(fire_adjacent, 'time', SimpleNamespace(monotonic=lambda: next(now)))
    monkeypatch.setattr(fire_adjacent, 'os', SimpleNamespace(read=lambda _, size: stream.read(min(size, 3))))
    source = SimpleNamespace(fileno=lambda: 0)
    while True:
        image = pipe.read(source)
        if image:
            return image


def test_pipe_burst_preserves_decode_interval_and_prior_picture(monkeypatch):
    pipe = fire_adjacent.CameraPipe(True, PERMIT.stamp, opened_tick=100.)
    stream = BytesIO(packet(1, 100010000) + packet(2, 100150000, prior=True) + packet(3, 100290000))
    batch = Capture()
    for clock in (iter([100.480001]), iter([100.480130, 100.480331])):
        at, raw, pair, earlier = deliver(monkeypatch, stream, pipe, clock)
        batch.append((at, raw))
        batch.media.append(pair)
        batch.deliveries.append(pipe.delivery)
    assert [at for at, _ in batch] == [PERMIT.stamp(100.01), PERMIT.stamp(100.29)]
    assert earlier[0] == PERMIT.stamp(100.15)
    assert batch.deliveries[1]-batch.deliveries[0] == timedelta(microseconds=330)
    timeline = Timeline()
    parts = list(timeline.sections(batch))
    assert len(parts) == 1
    results = [{}, {}]
    timeline.before(batch, {})
    timeline.after(batch, results, {})
    assert not timeline.broken
    assert timeline.data['max_receive_ms'] == 0
    assert timeline.data['max_decode_ms'] == 280
    assert timeline.data['max_decode_wait_us'] == 470001
    assert timeline.data['decode_wait_us'] == 470001 + 190331
    assert [r['reader_received_at'] for r in results] == [v.isoformat() for v in batch.deliveries]
    # The skipped packet was read independently, not at the later sample's delivery.
    assert len(pipe.lookback_deliveries) == 1
    batch.lookback_deliveries.update(pipe.lookback_deliveries)
    batch.insert_recovered(1, earlier, results, {})
    assert len(batch) == len(batch.deliveries) == len(batch.media) == len(results) == 3
    assert batch.deliveries[1] == PERMIT.stamp(100.480130) < batch.deliveries[2]
    assert datetime.fromisoformat(results[1]['reader_received_at']) == batch.deliveries[1]
    assert timeline.data['decode_samples'] == 2


@pytest.mark.parametrize('delay_ms,expected', [(1700, set()), (2050, set()), (2400, {0})])
def test_new_segment_requires_both_decode_and_delivery_continuity(delay_ms, expected):
    data = dict(received_through=PERMIT.stamp(100.05).isoformat(), analyzed_through=AT.isoformat())
    next_batch = Capture()
    next_batch.append((PERMIT.stamp(101.6), b'picture'))
    next_batch.deliveries.append(AT + timedelta(milliseconds=delay_ms))
    assert arrival_breaks(data, next_batch) == expected


def test_missing_prior_receipt_keeps_primary_photo_and_does_not_forge_arrival():
    batch = Capture()
    batch.append((PERMIT.stamp(100.29), b'primary'))
    batch.deliveries.append(PERMIT.stamp(100.48))
    batch.media.append((300000, 3))
    rows = [dict(alarm=False)]
    with pytest.raises(ValueError, match='prior frame receipt'):
        batch.insert_recovered(0, (PERMIT.stamp(100.15), b'prior', 150000, 2), rows, dict(alarm=True))
    assert len(batch) == len(batch.media) == len(batch.deliveries) == len(rows) == 1
    assert not rows[0]['alarm']


@pytest.mark.parametrize('payload', [
    packet(1, 99999999), packet(1, 101000001), packet(1, 100000001, marker=False),
    packet(1, 100090000, prior=True) + packet(2, 100050000),
    packet(1, 100090000, prior=True) + packet(2, 100090000),
])
def test_invalid_decode_packet_is_never_treated_as_a_fresh_photo(monkeypatch, payload):
    with pytest.raises(ValueError, match='clock format|decode time'):
        deliver(monkeypatch, BytesIO(payload), fire_adjacent.CameraPipe(True, PERMIT.stamp,
                                                                        opened_tick=100.), iter([101., 101.]))


@pytest.mark.parametrize('first,second,lag', [(10, 260, 2500), (10, 2210, 0)])
def test_decode_or_reader_stall_still_breaks_comparison(first, second, lag):
    batch = Capture()
    for i, ms in enumerate((first, second)):
        stamp = AT + timedelta(milliseconds=ms)
        batch.append((stamp, b'photo'))
        batch.media.append((100000 + 250000*i, 1+i))
        # In the second case, deliveries are close but local decoding stalled.
        wait = lag*i if lag else (2050 if not i else 0)
        batch.deliveries.append(stamp + timedelta(milliseconds=wait))
    timeline = Timeline()
    a, b = timeline.sections(batch)
    assert a.deliveries + b.deliveries == batch.deliveries
    timeline.before(a, {})
    assert not timeline.broken
    timeline.before(b, {})
    assert timeline.broken and timeline.data['gaps'] == 1


def test_partial_or_impossible_receipts_are_not_a_legacy_capture():
    batch = Capture()
    batch.extend([(AT, b'first'), (AT + timedelta(seconds=1), b'second')])
    batch.media.extend([(10000, 1), (1010000, 2)])
    batch.deliveries = [AT]
    with pytest.raises(ValueError, match='Incomplete'):
        list(Timeline().sections(batch))
    batch.deliveries.append(AT)
    with pytest.raises(ValueError, match='precedes'):
        list(Timeline().sections(batch))
