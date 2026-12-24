"""Measured picture coverage within one authorization for continuous video.

Use committed decoder intervals, never the lease, frame count, or last heartbeat.
Only counters and the high-water mark survive a new read. Times are integer
milliseconds from the epoch. Day boundaries are in China Standard Time.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from .fire_media_clock import MAX_INTERVAL_US, UNKNOWN

_ZONE = timezone(timedelta(hours=8))
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_DAY = 86_400_000
_OFFSET = 8 * 3_600_000
_KEEP = 31
_FIELDS = ("clear_ms", "limited_ms", "frozen_ms", "unverified_ms")
_CLEAR, _LIMITED, _FROZEN, _UNCERTAIN = range(4)
_REASONS = frozenset(("untimed", "cut", "clock", "analysis", "stale", "adjacent",
                      "view_changed", "transition", "unconfirmed", "checking", "legacy"))


def _ms(at):
    if at.utcoffset() is None:
        raise ValueError("Missing capture timezone")
    return (at - _EPOCH) // timedelta(milliseconds=1)


def _day(t):
    return (t + _OFFSET) // _DAY


def _midnight(day):
    return day * _DAY - _OFFSET


def begin(data, at):
    start = _ms(at)
    return dict(activation=data["activation"], since=start, through=start, totals={})


def _valid(data, ledger):
    if not isinstance(ledger, dict) or ledger.get("activation") != data.get("activation"):
        return False
    first, last, totals = (ledger.get(k) for k in ("since", "through", "totals"))
    if (type(first) is not int or type(last) is not int or first > last
            or not isinstance(totals, dict) or len(totals) > _KEEP):
        return False
    try:
        if first < _ms(datetime.fromisoformat(data["started_at"])):
            return False
        for key, amounts in totals.items():
            day = int(key)
            if (str(day) != key or not _day(last) - _KEEP < day <= _day(last)
                    or not isinstance(amounts, list) or len(amounts) != len(_FIELDS)
                    or any(type(v) is not int or v < 0 for v in amounts)
                    or sum(amounts) > min(last, _midnight(day + 1)) - max(first, _midnight(day))):
                return False
    except (KeyError, ValueError, TypeError, OverflowError):
        return False
    return True


def _state(result):
    issue = result.get("observation_issue")
    if issue == "frozen":
        return _FROZEN
    if (result.get("comparison_failed") or result.get("view_changed")
            or result.get("view_stable") is False or result.get("adjacent")
            or issue in ("stale", "auxiliary_unavailable")):
        return _UNCERTAIN
    if (issue == "low_detail" or result.get("signal_missing")
            or result.get("lower_detail_only") or result.get("visibility") == "limited"):
        return _LIMITED
    # Readable detail alone is insufficient. This includes an older processor
    # that returned no decision, or an interrupted reference warm-up.
    if (result.get("visibility") == "detail" and result.get("view_stable") is True
            and not result.get("view_check")):
        return _CLEAR
    return _UNCERTAIN


def _breakdown(values, key, total):
    """Read only complete, recognized breakdowns. Old counters stay authoritative."""
    day = values.get(key) if isinstance(values, dict) else None
    if (not isinstance(day, dict) or not day or not day.keys() <= _REASONS
            or any(type(v) is not int or v <= 0 for v in day.values()) or sum(day.values()) != total):
        return {}
    return day.copy()


def _uncertain_reason(result):
    if result.get("comparison_failed") or result.get("observation_issue") == "auxiliary_unavailable":
        return "analysis"
    if result.get("observation_issue") == "stale":
        return "stale"
    if result.get("adjacent"):
        return "adjacent"
    if result.get("view_changed"):
        return "view_changed"
    if result.get("view_check") in ("transition", "checking"):
        return result["view_check"]
    return "unconfirmed"


def _interval(a, b, cut, drift):
    start, pts, n, pixels, left, before = a
    end, tick, ordinal, frame, right, after = b
    wall = (end - start) // timedelta(microseconds=1)
    if not 0 < wall <= MAX_INTERVAL_US:
        return None, 0, None
    if cut or pts == UNKNOWN or tick == UNKNOWN or n >= ordinal:
        return _UNCERTAIN, 0, "untimed" if UNKNOWN in (pts, tick) else "cut"
    media = tick - pts
    delta = wall - media
    drift += delta
    if not 0 < media <= MAX_INTERVAL_US or max(abs(delta), abs(drift)) > 500_000:
        return _UNCERTAIN, drift, "clock"
    if pixels == frame or _FROZEN in (left, right):
        return _FROZEN, drift, None
    # The first uncertain comparison after losing a view is not a recovery.
    # Assign the interval once, prioritizing a confirmed loss at either end.
    if "view_changed" in (before, after):
        return _UNCERTAIN, drift, "view_changed"
    return max(left, right), drift, after or before


class ContinuousRead:
    """One instance per receipt. Never join the last frame to a new read."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.last = None
        self.drift = 0
        self.unverified_ms = {}

    def record(self, data, batch, results):
        old = data.get("coverage")
        if old is None:
            # Upgrades have no historical frame pairs. Begin at the first
            # measured image instead of backfilling the entire old watch.
            old = begin(data, batch[0][0])
        if not _valid(data, old):
            self.last = None
            return old
        through = old["through"]
        totals = dict(old["totals"])
        # Receipt counters cover one read. The dated copy survives a handoff
        # and splits the same interval at midnight like the four totals.
        daily = old.get("reasons")
        daily = dict(daily) if isinstance(daily, dict) else {}
        reasons = dict(self.unverified_ms)
        for i, ((at, jpeg), (pts, ordinal), result) in enumerate(zip(batch, batch.media, results, strict=True)):
            end = _ms(at)
            if end < through:
                self.last = None
                self.drift = 0
                continue
            state = _state(result)
            current = (at, pts, ordinal, sha256(jpeg).digest(), state,
                       _uncertain_reason(result) if state == _UNCERTAIN else None)
            if self.last is not None and _ms(self.last[0]) == through:
                kind, self.drift, reason = _interval(self.last, current, i in batch.cuts, self.drift)
                if reason:
                    reasons[reason] = reasons.get(reason, 0) + end-through
                if kind is not None:
                    while through < end:
                        day = _day(through)
                        stop = min(end, _midnight(day + 1))
                        key = str(day)
                        amounts = list(totals.get(key, [0] * len(_FIELDS)))
                        if reason and stop > through:
                            prior = amounts[_UNCERTAIN]
                            causes = _breakdown(daily, key, prior)
                            if prior and not causes:
                                causes["legacy"] = prior
                            causes[reason] = causes.get(reason, 0) + stop - through
                            daily[key] = causes
                        amounts[kind] += stop - through
                        totals[key] = amounts
                        through = stop
            through = end
            self.last = current
        kept = {k: v for k, v in totals.items() if int(k) > _day(through) - _KEEP}
        self.unverified_ms = reasons
        return {**old, "through": through, "totals": kept,
                "reasons": {key:daily[key] for key in kept if key in daily}}


def summary(data, at, *, history=False):
    ledger = data.get("coverage")
    if not data.get("continuous") or not _valid(data, ledger):
        return None
    now, first = _ms(at), ledger["since"]
    if now < ledger["through"]:
        return None
    current = _day(now)
    days = []
    for day in range(current, max(_day(first) - 1, current - (_KEEP if history else 1)), -1):
        start = _midnight(day)
        elapsed = min(now, start + _DAY) - max(first, start)
        amounts = ledger["totals"].get(str(day), [0] * len(_FIELDS))
        date = (_EPOCH + timedelta(days=day)).date().isoformat()
        days.append(dict(date=date, elapsed_ms=elapsed, gap_ms=elapsed - sum(amounts),
                         **dict(zip(_FIELDS, amounts, strict=True))))
        if history and (causes := _breakdown(ledger.get("reasons"), str(day), amounts[_UNCERTAIN])):
            days[-1]["reasons"] = causes
    since = (_EPOCH + timedelta(milliseconds=first)).astimezone(_ZONE)
    report = dict(since=since.isoformat(), as_of=at.astimezone(_ZONE).isoformat(), today=days[0])
    if history:
        report["days"] = days
    return report
