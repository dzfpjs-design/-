"""Stable camera-day roles for local review learning, independent of queue delays."""
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .contracts import digest
from .models import Audit

POLICY = 'observed-shanghai-linked-origin-v3'
LOCAL = ZoneInfo('Asia/Shanghai')


def current(candidate):
    return isinstance(candidate, dict) and candidate.get('partition') == POLICY


def usable(data):
    """Keep labels and consent. An older split must never serve, publish or roll back."""
    out = dict(data)
    out['history'] = [item for item in data.get('history', []) if current(item)]
    stale = False
    for key in ('active', 'candidate'):
        if out.get(key) and not current(out[key]):
            out.pop(key)
            stale = True
    # Older interrupted authorizations saved only this message, without a retry flag.
    if (out.get('authorized_by') and not out.get('candidate') and not out.get('active')
            and out.get('note') == '部分原图不可用，请先核对归档资料。'):
        out.update(needs_evaluation=True, note='请在原图恢复后重新评估。')
    if stale:
        out.update(needs_evaluation=True, note='已保留复核记录，请重新评估补查方案。')
    return out


def capture_day(observed, source):
    # The video worker records reception, not a verified device exposure clock.
    if (not isinstance(observed, datetime) or not isinstance(source, datetime) or
            observed.utcoffset() is None or source.utcoffset() is None or
            observed.astimezone(timezone.utc) != source.astimezone(timezone.utc)):
        raise ValueError('观测时间与原始记录不一致，请先核对画面。')
    return observed.astimezone(LOCAL).date().isoformat()


def role(channel, day):
    return 'holdout' if int(digest([channel, day])[:8], 16) % 3 == 0 else 'train'


def links(db, workspace, grant):
    """Only the latest authorized relationship counts. An undo cancels the edge."""
    from .fire_camera_pairs import _ACTION
    events = db.execute(select(Audit.object_id, Audit.data).where(
        Audit.workspace_id == workspace, Audit.action == _ACTION,
        Audit.data['app'].as_string() == grant.app_id,
        Audit.data['release'].as_string() == grant.release_id))
    latest = {}
    for later, data in events:
        earlier = data.get('previous')
        rev, decision = data.get('revision'), data.get('decision')
        if (not isinstance(earlier, str) or not earlier or not later or earlier == later or
                type(rev) is not int or rev < 1 or decision not in ('same', 'different', 'undo')):
            raise ValueError('请核对相邻报警的复核记录。')
        key = (earlier, later)
        if key not in latest or latest[key][0] < rev:
            latest[key] = rev, decision
        elif latest[key][0] == rev and latest[key][1] != decision:
            raise ValueError('相邻报警的复核记录不一致。')
    return sorted(pair for pair, (_, verdict) in latest.items() if verdict == 'same')


def components(tasks, pairs):
    """Include transitive links through tasks without a labelled frame."""
    parent = {key: key for key in tasks}

    def root(key):
        parent.setdefault(key, key)
        while key != parent[key]:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for left, right in pairs:
        a, b = root(left), root(right)
        parent[max(a, b)] = min(a, b)
    # Attaching an unlabelled alarm must not rename an otherwise unchanged
    # case during the publication or rollback check.
    canonical = {}
    for key in sorted(tasks):
        canonical.setdefault(root(key), key)
    return {key: canonical[root(key)] for key in tasks}


def examples(channel, records, pairs, *, later=()):
    # New evidence can disqualify an older component. It must never contribute
    # a row or change the canonical identity of an otherwise unchanged sample.
    all_rows = [*records, *later]
    grouped = components({task for task, _, _ in all_rows}, pairs)
    names = {}
    for task in sorted({t for t, _, _ in records}):
        names.setdefault(grouped[task],task)
    roles = defaultdict(set)
    labels = defaultdict(set)
    for task, day, row in all_rows:
        key = grouped[task]
        roles[key].add(role(channel, day))
        labels[key].add(row['positive'])
    # Day assignments may already have been used by an older model. Moving
    # even one day when a late record arrives would contaminate its holdout.
    eligible = {key for key in roles if len(roles[key]) == len(labels[key]) == 1}
    return [dict(row, group=names[grouped[task]], split=role(channel, day), captured_day=day)
            for task, day, row in records if grouped[task] in eligible]


def snapshot(channel, captures, pairs, revision):
    """Reconstruct a release from its own rows under today's exclusion rules."""
    records,origins,later = [],[],[]
    owners = {}
    links = list(pairs)
    for version,origin,record in captures:
        task,_,frame = record
        # A redirected copy of the exact same capture remains dependent even
        # when no one has explicitly associated its two incident records.
        sha = frame.get('frame_sha256')
        if sha and (first:=owners.setdefault(sha,task))!=task:
            links.append((first,task))
        # Auxiliary outages can disqualify a mixed incident but cannot
        # contribute an example to either training or holdout metrics.
        if version<=revision and frame.get('secondary_score') is not None:
            records.append(record)
            origins.append(origin)
        else:
            later.append(record)
    eligible = examples(channel,records,links,later=later)
    return eligible,digest([POLICY,origins,records,eligible])


def still_supported(active,channel,captures,pairs,challenges):
    if not current(active):
        return False
    try:
        _,proof = snapshot(channel,captures,pairs,active['revision'])
        return proof==active['training_digest'] and not objection(active['model'],challenges)
    except (KeyError,TypeError,ValueError,OverflowError):
        return False


def objection(model, rows):
    """Even cases unsuitable for scoring can disprove a proposed extra review."""
    from .fire_learning import localized, predict
    for row in rows:
        if row['positive'] and row.get('region') is None:
            continue
        if not predict(model, row)['follow_up']:
            continue
        if not row['positive']:
            return '新增补查涉及已排除烟雾的画面，保留原方案。'
        if not localized(row, row['region'], model['threshold']):
            return '新增补查位置与标记的烟羽不符，保留原方案。'
    return None
