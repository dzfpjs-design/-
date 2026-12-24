"""Read closed continuous watches only through the current, authorized camera.

One watch stores at most eight audit references. No prior images, labels, or
day ledgers are loaded in the fleet overview or in the frame processing loop.
"""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select

from . import fire_watch_coverage as clock
from .contracts import digest
from .models import Audit

_LIMIT = 8
_STOP = 'industry.video.stop'


def _scope(row):
    data = row.data
    # A legacy stop must succeed even when the old grant proof is missing.
    # A missing proof cannot match a newly authorized camera.
    return digest([row.workspace_id, row.id, row.grant_id, row.channel_id, row.actor_id,
                   data.get('grant'), data.get('proof'), data.get('monitoring_consent'),
                   data.get('models'), data.get('automation'), data.get('continuous'),
                   data.get('retain_before', False)])


def _links(row):
    value = row.data.get('coverage_links')
    if isinstance(value, dict) and value.get('scope') == _scope(row):
        links = value.get('records')
        if isinstance(links, list) and 0 < len(links) <= _LIMIT:
            return links
    return []


def carry(row, previous):
    """Only a continuous start immediately following a matching stop can carry references."""
    links = previous.get('coverage_links') if previous else None
    # A poll never creates continuous exposure. Follow only an unbroken
    # sequence of polls from the first activation, never a lost receipt.
    if (previous and previous.get('continuous') is False and not links and not previous.get('coverage')
            and (previous.get('activation') == 1 or previous.get('no_earlier_coverage') is True)):
        row.data = {**row.data, 'no_earlier_coverage': True}
    if (isinstance(links,dict) and row.data.get('continuous') and previous.get('continuous')
            and links.get('scope') == _scope(row)):
        row.data = {**row.data, 'coverage_links': links}


def close(db, p, row, details):
    """Preserve the stop receipt and its binding in the same transaction."""
    scope = _scope(row)
    receipt = dict(details, coverage_scope=scope, activation=row.data.get('activation'),
                   started_at=row.data['started_at'])
    if row.data.get('no_earlier_coverage') is True:
        receipt['no_earlier_coverage'] = True
    key = str(uuid4())
    db.add(Audit(id=key, workspace_id=p.workspace_id, actor_id=p.user_id,
                 action=_STOP, object_id=row.id, data=receipt))
    records = [[key, digest(receipt)], *_links(row)[:_LIMIT-1]]
    row.data = {**row.data, 'coverage_links': dict(scope=scope, records=records)}


def _period(receipt, next_start, cutoff):
    # Require the full stop report to balance, including day boundaries.
    # Rebuild only the integer counters, never return arbitrary audit fields.
    closed = receipt['coverage']
    since = datetime.fromisoformat(receipt['started_at'])
    end = datetime.fromisoformat(closed['as_of'])
    if not since <= end <= next_start:
        raise ValueError("Overlapping watches")
    data = dict(activation=receipt['activation'], continuous=True, started_at=receipt['started_at'])
    ledger = clock.begin(data, since)
    ledger['through'] = clock._ms(end)
    days = closed['days']
    if not isinstance(days, list) or not 0 < len(days) <= clock._KEEP:
        raise ValueError("Invalid day count")
    for item in days:
        day = datetime.fromisoformat(item['date']).replace(tzinfo=clock._ZONE)
        key = str(clock._day(clock._ms(day)))
        ledger['totals'][key] = [item[k] for k in clock._FIELDS]
        if 'reasons' in item:
            ledger.setdefault('reasons', {})[key] = item['reasons']
    data['coverage'] = ledger
    rebuilt = clock.summary(data, end, history=True)
    if not rebuilt or digest(rebuilt) != digest(closed):
        raise ValueError("Invalid stop coverage")
    if end < cutoff:
        return None, since
    retained = [day for day in rebuilt['days'] if day['date'] >= cutoff.date().isoformat()]
    pause = clock._ms(next_start) - clock._ms(end)
    return dict(since=max(since,cutoff).astimezone(clock._ZONE).isoformat(),
                as_of=rebuilt['as_of'], pause_after_ms=pause, days=retained), since


def _read(db, row, report):
    result = report['previous']
    expected = row.data['activation']
    next_start = datetime.fromisoformat(row.data['started_at'])
    if clock._ms(next_start) != clock._ms(datetime.fromisoformat(report['since'])):
        return False
    links = _links(row)
    if not links:
        return expected == 1 or row.data.get('no_earlier_coverage') is True
    keys = [str(UUID(key)) for key, signature in links]
    if len(set(keys)) != len(keys):
        return False
    receipts = {item.id:item.data for item in db.scalars(select(Audit).where(
        Audit.workspace_id == row.workspace_id, Audit.object_id == row.id,
        Audit.action == _STOP, Audit.id.in_(keys)))}
    today = datetime.fromisoformat(report['as_of']).astimezone(clock._ZONE)
    cutoff = today.replace(hour=0,minute=0,second=0,microsecond=0) - timedelta(days=clock._KEEP-1)
    for key, signature in links:
        receipt = receipts[key]
        if (digest(receipt) != signature or receipt['coverage_scope'] != _scope(row)
                or receipt['grant'] != row.grant_id or receipt['channel'] != row.channel_id
                or type(receipt['revision']) is not int or receipt['revision']+1 != expected
                or type(receipt['activation']) is not int
                or not 0 < receipt['activation'] < receipt['revision']):
            return False
        period, next_start = _period(receipt, next_start, cutoff)
        if period is not None:
            result.append(period)
        if next_start < cutoff:
            return False
        expected = receipt['activation']
    return expected == 1 or receipt.get('no_earlier_coverage') is True


def _daily(report):
    """Add non-overlapping spans only. Pauses are never counted as read failures."""
    totals = {}
    fields = ('elapsed_ms', 'gap_ms', *clock._FIELDS)

    def day(date):
        return totals.setdefault(date, dict.fromkeys(fields, 0) | dict(date=date, pause_ms=0, periods=0))

    for period in [report, *report['previous']]:
        for entry in period['days']:
            current = day(entry['date'])
            for field in fields:
                current[field] += entry[field]
            if entry['unverified_ms']:
                causes = current.setdefault('reasons', {})
                for kind, value in entry.get('reasons', {'legacy': entry['unverified_ms']}).items():
                    causes[kind] = causes.get(kind, 0) + value
            current['periods'] += int(entry['elapsed_ms'] > 0)
        if period is report:
            continue
        stamp = clock._ms(datetime.fromisoformat(period['as_of']))
        limit = stamp + period['pause_after_ms']
        while stamp < limit:
            ordinal = clock._day(stamp)
            stop = min(limit, clock._midnight(ordinal + 1))
            current = day((clock._EPOCH + timedelta(days=ordinal)).date().isoformat())
            current['pause_ms'] += stop - stamp
            stamp = stop
    return [totals[key] for key in sorted(totals, reverse=True)]


def summary(db, row, report):
    if report is None or 'days' not in report:
        return report
    result = {**report, 'previous': []}
    try:
        complete = _read(db, row, result)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        complete = False
    if result['previous']:
        result['daily'] = _daily(result)
    return {**result, 'previous_incomplete': not complete}
