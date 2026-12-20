"""Lease-local JPEG quality experiment. The decoder imports this file without the application."""
import math
import os
from struct import Struct
import time

BOOST = 3.0
COOLDOWN = 12.0
_REQUEST = Struct(">dd")
HIGH = 1 << 31
FALLBACK = 1 << 30


def eligible(rows):
    """One compact weak detection can request detail, never change a previous decision."""
    from generic_agents.smoke_sequence import _box, _unit
    if not rows or len(rows) > 5:
        return False
    weak = False
    for row in rows:
        p, s = row.get("primary"), row.get("secondary")
        if not _unit(p) or not _unit(s) or p >= .5:
            return False
        for prob, floor, key in ((p, .2, "box"), (s, .5, "secondary_box")):
            box = _box(row.get(key))
            if prob >= floor and box and (box[2]-box[0])*(box[3]-box[1]) < .15:
                weak = True
    return weak


class Controller:
    """Owned by a single authorized reader. No queue, image copies or shared camera state."""

    def __init__(self, mode, deadline):
        self.inspector = None
        if mode not in ("adaptive", "high", "same"):
            raise ValueError("Unknown picture mode")
        self.mode, self.deadline = mode, deadline
        self.fd = None
        self.next_at = -math.inf
        self.counts = dict(mode=mode, requests=0, dropped=0, high=0, standard=0,
                           fallback=0, bytes=0, adjacent=0, adjacent_bytes=0)

    def attach(self, stream):
        if self.mode == "adaptive":
            fd = stream.fileno()
            try:
                os.set_blocking(fd, False)
            except (OSError, ValueError, AttributeError):
                self.counts["dropped"] += 1
                return
            self.fd = fd

    def record(self, flag, size, prior):
        if flag not in (0, HIGH, FALLBACK):
            raise ValueError("Invalid JPEG status")
        if prior:
            self.counts["adjacent"] += 1
            self.counts["adjacent_bytes"] += size
        else:
            self.counts["high" if flag == HIGH else "standard"] += 1
            self.counts["bytes"] += size
        if flag == FALLBACK:
            self.counts["fallback"] += 1

    def committed(self, results, capture_tick):
        at = time.monotonic()
        if (self.fd is None or at < self.next_at or at >= self.deadline
                or not 0 <= at-capture_tick <= 2
                or any(r.get("alarm") is not False or r.get("view_changed") or r.get("signal_missing")
                       or r.get("comparison_failed") or r.get("observation_issue") in
                       ("stale", "frozen", "low_detail", "auxiliary_unavailable") for r in results)):
            return
        if not eligible([dict(primary=r.get("smoke_probability"), secondary=r.get("secondary_score"),
                              box=r.get("box"), secondary_box=r.get("secondary_box")) for r in results]):
            return
        data = _REQUEST.pack(at, min(self.deadline, at+BOOST))
        try:
            if os.write(self.fd, data) != len(data):
                self.fd = None
                self.counts["dropped"] += 1
                return
        except BlockingIOError:
            self.counts["dropped"] += 1
            return
        except OSError:
            self.counts["dropped"] += 1
            self.fd = None
            return
        self.counts["requests"] += 1
        self.next_at = at+COOLDOWN


class Window:
    """Only a frame acquired strictly after a valid command may use it."""

    def __init__(self, fd, deadline):
        self.fd = None
        self.deadline = deadline
        self.since = self.until = -math.inf
        self.last = None
        self.buf = bytearray()
        try:
            os.set_blocking(fd, False)
            self.fd = fd
        except (OSError, ValueError, AttributeError):
            pass

    def active(self, tick, continuous=True):
        if self.fd is None or tick >= self.deadline:
            return False
        if not continuous or (self.last is not None and not 0 < tick-self.last <= 2):
            self.until = -math.inf
            self.since = tick
        self.last = tick
        try:
            data = os.read(self.fd, _REQUEST.size-len(self.buf))
            if not data:
                self.fd = None
                return False
            self.buf.extend(data)
            if len(self.buf) == _REQUEST.size:
                start, end = _REQUEST.unpack(self.buf)
                self.buf.clear()
                if (math.isfinite(start) and 0 <= start < end <= self.deadline
                        and end-start <= BOOST and start > self.since):
                    self.since, self.until = start, end
        except BlockingIOError:
            pass
        except OSError:
            self.fd = None
            return False
        return self.since < tick < self.until


def second_index(rows):
    """At most one same-exposure check for a subthreshold peak. Never displace an alarm."""
    from generic_agents.smoke_sequence import _box, _unit
    if not 1 <= len(rows) <= 5 or any(not _unit(r.get("primary")) for r in rows):
        return None
    index = max(range(len(rows)), key=lambda i: rows[i]["primary"])
    peak = rows[index]
    if .4 <= peak["primary"] < .5 and _box(peak.get("box")):
        return index
    return None


def supported(standard_row, detail_row):
    from generic_agents.smoke_sequence import _aligned, _box, _unit
    high = detail_row.get("primary")
    a, b = _box(standard_row.get("box")), _box(detail_row.get("box"))
    return bool(a and b and second_index([standard_row]) == 0 and _unit(high)
                and high >= .5 and _aligned(a, b, .5))
