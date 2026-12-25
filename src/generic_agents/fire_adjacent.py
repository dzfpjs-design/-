"""In-memory lookback on one continuous, authorized camera read."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import time
from struct import Struct

from .fire_media_clock import HEADER, UNKNOWN
from .fire_visibility import breaks_view
from .smoke_sequence import _aligned


_LENGTH = Struct('>I')
_SKIPPED = Struct('>qI')
_FLAG = 1 << 31
_TIMED = 1 << 30


class ReviewBusy(Exception):
    """A supplemental pair had no immediate capacity. No score was produced."""


class CameraPipe:
    """Consume one bounded chunk per readiness signal so partial frames cannot block a flush."""
    def __init__(self, adjacent=False, timestamp=None, *, interval_review=False, quality=None,
                 opened_tick=None):
        if opened_tick is not None and not timestamp:
            raise ValueError('Missing camera time reference')
        self.opened_tick = opened_tick
        self.delivery = None
        self.prior_us = None
        self.pending_deliveries = {}
        self.lookback_deliveries = {}
        self.quality = quality
        self.timestamp = timestamp
        self.enabled = adjacent
        self.extended = adjacent and interval_review
        self.interval = ()
        self.buf = bytearray()
        self.target = HEADER.size
        self.header = None
        self.payload = False
        self.skipped = []
        self.last = None

    def read(self, stream):
        part = os.read(stream.fileno(), self.target-len(self.buf))
        if not part:
            raise EOFError('stream ended')
        self.buf.extend(part)
        if len(self.buf) != self.target:
            return None
        if self.header is None:
            pts, number = HEADER.unpack(self.buf)
            prior = bool(number & _FLAG)
            timed = bool(number & _TIMED)
            if timed != (not prior and self.opened_tick is not None):
                raise ValueError('Unexpected camera clock format')
            number &= ~(_FLAG | _TIMED)
            if not number or (prior and not self.enabled):
                raise ValueError('Unexpected camera packet')
            self.header = pts, number, prior
            self.target += _SKIPPED.size if prior or timed else _LENGTH.size
            return None
        pts, number, prior = self.header
        if not self.payload:
            size, = _LENGTH.unpack_from(self.buf, self.target-_LENGTH.size)
            if self.quality is not None:
                from .fire_video_quality import HIGH, FALLBACK
                self.flag = size & (HIGH | FALLBACK)
                size &= ~(HIGH | FALLBACK)
            if not 0 < size <= 1024*1024:
                raise ValueError('frame size exceeded')
            self.target += size
            self.payload = True
            return None
        timed = self.opened_tick is not None
        start = HEADER.size + (_SKIPPED.size if prior or timed else _LENGTH.size)
        raw = bytes(memoryview(self.buf)[start:])
        if not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):
            raise ValueError('invalid JPEG')
        if self.quality is not None:
            self.quality.record(self.flag, len(raw), prior)
        if prior or timed:
            epoch, _ = _SKIPPED.unpack_from(self.buf, HEADER.size)
        if timed:
            read_tick = time.monotonic()
            if (not round(self.opened_tick*1_000_000) <= epoch <= round(read_tick*1_000_000)
                    or (self.prior_us is not None and epoch <= self.prior_us)):
                raise ValueError('Camera decode time outside the active read or out of order')
            self.prior_us = epoch
            delivered = self.timestamp(round(read_tick*1_000_000)/1_000_000)
        self.buf.clear()
        self.target, self.header, self.payload = HEADER.size, None, False
        if prior:
            if len(self.skipped)>=(4 if self.extended else 1):
                raise ValueError('Too many preceding frames for a single sample')
            stamp = (self.timestamp(epoch/1_000_000) if self.timestamp else
                     datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(microseconds=epoch))
            self.skipped.append((stamp,raw,pts,number))
            if timed:
                self.pending_deliveries[stamp, number] = delivered
            return None
        if timed:
            received = self.timestamp(epoch/1_000_000)
            self.delivery = delivered
            self.lookback_deliveries, self.pending_deliveries = self.pending_deliveries, {}
        else:
            received = self.timestamp() if self.timestamp else datetime.now().astimezone()
        skipped, self.skipped = self.skipped, []
        self.interval = ()
        if self.extended and self.last and skipped:
            start,image,media,n = self.last
            if (UNKNOWN<media<pts<=media+2_000_000 and start<received<=start+timedelta(seconds=2)
                    and all(self._ordered(a,b) for a,b in zip([self.last]+skipped,
                        skipped+[(received,raw,pts,number)]))):
                self.interval = tuple(frame for frame in skipped if frame[1] not in (image,raw))
            else:
                # A time reversal anywhere in the interval also invalidates
                # the last skipped image for the single-frame check.
                skipped = []
        earlier = skipped[-1] if skipped else None
        if earlier and not self._continuous(earlier, received, raw, pts, number):
            earlier = None
        if self.enabled:
            self.last = received, raw, pts, number
        return received, raw, (pts, number), earlier

    @staticmethod
    def _ordered(a,b):
        return a[0]<b[0] and a[2]<b[2] and a[3]<b[3]

    def _continuous(self, earlier, received, raw, pts, number):
        if self.last is None:
            return False
        prev, image, start, index = self.last
        at, picture, stamp, n = earlier
        return (index < n == number-1 and UNKNOWN < start < stamp < pts <= start+2_000_000
                and pts-stamp <= 250_000 and prev < at < received <= prev+timedelta(seconds=2)
                and received-at <= timedelta(milliseconds=500) and image != picture != raw)


def recover(batch, results, context, pins, validate, infer):
    """Only a separately scored primary detection can become evidence. No temporal state is shared."""
    threshold = context['threshold']
    if not batch.adjacent or any(r['alarm'] for r in results):
        return None
    choices = []
    for i, (r, (_, number)) in enumerate(zip(results, batch.media, strict=True)):
        if (number in batch.adjacent and not r.get('signal_missing') and not breaks_view(r) and r.get('box')
                and max(.4, threshold-.1) <= r['smoke_probability'] < threshold):
            choices.append(i)
    if not choices:
        return None
    # At most two chronological pairs in the normal four/five-image inference budget.
    ranked = sorted(choices, key=lambda i:results[i]['smoke_probability'], reverse=True)
    choices = sorted(ranked[:2])
    candidates = [batch.adjacent[batch.media[i][1]] for i in choices]
    isolated = dict(context, _check_pairs=True)
    pairs = [image for i,earlier in zip(choices,candidates,strict=True)
             for image in (earlier[:2], batch[i])]
    validate()
    checks = infer(pairs, isolated, pins, validate)
    validate()
    supported = []
    for i, frame, check, anchor in zip(choices, candidates, checks[::2], checks[1::2], strict=True):
        if (check['alarm'] and check['smoke_probability'] >= threshold and check.get('box')
                and check.get('pair_aligned') is True and not anchor['alarm']
                and all(not v.get('signal_missing') and not breaks_view(v) for v in (check,anchor))
                and _aligned(check['box'], results[i]['box'], .30)):
            supported.append((i,frame,check))
    stats = dict(checked=len(choices), confirmed=len(supported))
    if not supported:
        return stats
    # Keep one original at its chronological position, preserving all routine samples and clocks.
    i, (at,raw,pts,n), check = max(supported, key=lambda v:v[2]['smoke_probability'])
    check.pop('temporal_review', None)
    hint_pts, hint_number = batch.media[i]
    check['media_clock'] = dict(pts_us=pts, ordinal=n)
    check['adjacent'] = dict(trigger_ordinal=hint_number, trigger_pts_us=hint_pts,
                              trigger_sha=sha256(batch[i][1]).hexdigest(),
                              trigger_probability=results[i]['smoke_probability'])
    batch.insert_recovered(i, (at,raw,pts,n), results, check)
    return stats
