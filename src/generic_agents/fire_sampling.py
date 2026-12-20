"""Camera spot checks. Pictures live only in this restricted review table.

An unalerted frame is neither a field incident nor a negative training label.
Store it atomically with the capture, never in the general evidence library.
"""
from datetime import datetime, timedelta
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import DateTime, LargeBinary, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, mapped_column, undefer

from .contracts import digest
from .models import Audit, Base, Membership, Payload, Row, Scoped, User, now

MAX_PENDING = 12
TERM = timedelta(days=30)


class SpotFrame(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_fire_spot_frames'
    __table_args__ = (UniqueConstraint('scope', 'sha'),)
    scope: Mapped[str] = mapped_column(String(64), index=True)
    observed: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sha: Mapped[str] = mapped_column(String(64))
    image: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    label: Mapped[str | None] = mapped_column(String(16))


def is_admin(db, workspace, user):
    return bool(user and db.scalar(select(User.id).join(Membership, Membership.user_id == User.id)
        .where(User.id == user, User.active.is_(True), Membership.role == 'admin',
               Membership.workspace_id == workspace)))


def _frames(row):
    from .fire_review import _scope
    return select(SpotFrame).filter_by(workspace_id=row.workspace_id, scope=_scope(row))


def _policy(db, row):
    policy = row.data.get('sampling')
    if (policy and now() < datetime.fromisoformat(policy['until'])
            and is_admin(db, row.workspace_id, policy['owner'])):
        return policy
    return None


def hide_suggestions(row,stamp):
    """Suppress model overlays during blind sampling, even at a worker restart."""
    policy = row.data.get('sampling')
    if not policy:
        return False
    try:
        return stamp < datetime.fromisoformat(policy['until'])
    except (TypeError, KeyError, ValueError):
        return True


def consent(row):
    from .fire_review import _scope
    return digest(['fire-spot-v1', row.id, _scope(row), row.data.get('sampling')])


def configure(db, p, row, start, token):
    if token != consent(row):
        raise HTTPException(409, '机位或抽查设置已变化，请重新核对。')
    if bool(_policy(db, row)) == start:
        raise HTTPException(409, '请刷新抽查设置。')
    at = now()
    policy = dict(owner=p.user_id, since=at.isoformat(), until=(at+TERM).isoformat()) if start else None
    row.data = {**row.data, 'sampling': policy, 'sample_error': False}


def _integrity(frame):
    return digest([frame.scope, frame.sha, frame.observed.timestamp(), frame.data['features']])


def original(frame):
    if (not frame or sha256(frame.image).hexdigest() != frame.sha
            or frame.data.get('integrity') != _integrity(frame)):
        raise HTTPException(409, '无法核对抽查原图，请检查存储。')
    return frame.image


def _decisions(db, row, *, verify=False):
    """Bind every human decision, including uncertain labels, independently of training."""
    from .fire_learning import validate_mark
    query = _frames(row).where(SpotFrame.label.is_not(None)).order_by(SpotFrame.id)
    # PostgreSQL checks the archived bytes in place. Do not transfer the
    # camera's entire image history to a reader just to verify one hint.
    if verify:
        query = query.add_columns(func.encode(func.sha256(SpotFrame.image), 'hex'))
    decisions = []
    for record in db.execute(query.execution_options(yield_per=32)):
        frame = record[0]
        if verify and record[1] != frame.sha:
            raise HTTPException(409, '无法核对抽查原图，请检查存储。')
        integrity = _integrity(frame)
        if frame.data.get('integrity') != integrity or frame.label not in ('smoke', 'clear', 'uncertain'):
            raise HTTPException(409, '无法核对抽查记录。')
        validate_mark(frame)
        decisions.append((frame.id, frame.version, frame.label, frame.data.get('region'),
                          frame.data['label_revision'], frame.data['reviewer'], integrity))
    return decisions


def basis(db, row, *, verify=False):
    # Only written in the same transaction as an authorized label edit, after
    # verifying the previous set under the watch lock. Never trust a read to enroll it.
    return digest(_decisions(db, row, verify=verify))


def _legacy(db, row, version, decisions):
    """Reconstruct the last decision per image from pre-basis request receipts."""
    from .fire_review import _scope
    scope = _scope(row)
    receipts = select(Audit.object_id, Audit.actor_id, Audit.data).where(
        Audit.workspace_id == row.workspace_id, Audit.action == 'industry.fire.review',
        Audit.data['watch'].as_string() == row.id, Audit.data['action'].as_string() == 'spot_label')
    latest, revisions = {}, set()
    for request, actor, data in db.execute(receipts):
        revision, frame = data['version'], data['frame']
        fields = dict(action='spot_label', request_id=request, frame_id=frame,
                      label=data['label'], version=revision-1)
        if 'region' in data:
            fields['region'] = data['region']
        # The same watch id may have had several grants or model configurations.
        # Old receipts have no explicit scope. Their request digest binds it.
        if digest([row.id, scope, fields]) != data['signature']:
            continue
        if type(revision) is not int or not 0 < revision <= version or revision in revisions:
            return False
        revisions.add(revision)
        count, last = latest.get(frame, (1, None))
        if not last or revision > last[2]:
            last = (data['label'], data.get('region'), revision, actor)
        latest[frame] = count+1, last
    return len(latest) == len(decisions) and all(
        latest.get(identity) == (count, (label, region, revision, actor))
        for identity, count, label, region, revision, actor, _ in decisions)


def intact(db, row, book, *, verify=False):
    """A lost veto cannot look like a candidate with no false follow-ups."""
    try:
        if book and 'spot_basis' in book.data:
            return book.data['spot_basis'] == basis(db, row, verify=verify)
        return _legacy(db, row, book.version if book else 0, _decisions(db, row, verify=verify))
    except (HTTPException, KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return False


def collect(db, row, grant, batch, results):
    """Called under the watch lock, only for an automatic, unalerted batch."""
    from .evidence import inspect_content
    from .fire_review import FireFrame, _features, _scope

    if not row.data.get('sampling') or any(r['alarm'] or r['follow_up'] for r in results):
        return
    start = datetime.fromisoformat(row.data['sampling']['since'])
    stamp = batch[-1][0]
    if stamp < start or stamp >= datetime.fromisoformat(row.data['sampling']['until']):
        return
    # Vary the sample time and frame, without inspecting scores or learning
    # feedback. A restart or toggling consent cannot bypass the minimum gap.
    query = _frames(row)
    prior = db.scalar(query.with_only_columns(func.max(SpotFrame.observed)))
    scope = _scope(row)
    seed = digest([scope, prior.timestamp() if prior else None])
    earliest = prior + timedelta(hours=6, seconds=int(seed[:8],16) % 7200) if prior else start
    if stamp < earliest or not _policy(db, row):
        return
    if db.scalar(query.where(SpotFrame.label.is_(None)).with_only_columns(func.count(SpotFrame.id))) >= MAX_PENDING:
        return
    i = int(seed[8:16],16) % len(batch)
    at, raw = batch[i]
    if not max(start, earliest) <= at <= now() or len(raw) > 1024*1024:
        return
    sha = sha256(raw).hexdigest()
    from .fire_detail_review import Detail
    if db.scalar(select(Detail.id).filter_by(workspace_id=row.workspace_id, sha=sha).limit(1)):
        return
    if db.scalar(query.where(SpotFrame.sha == sha).with_only_columns(SpotFrame.id)):
        return
    if db.scalar(select(FireFrame.id).where(FireFrame.workspace_id == row.workspace_id,
            FireFrame.scope == scope, FireFrame.data['sha'].as_string() == sha,
            FireFrame.observed < at).limit(1)):
        return
    inspect_content(raw, 'image/jpeg')
    frame = SpotFrame(workspace_id=row.workspace_id, scope=scope, observed=at, sha=sha, image=raw,
                      data=dict(features=_features(results[i],row,grant), since=start.isoformat()))
    frame.data['integrity'] = _integrity(frame)
    db.add(frame)
    db.flush()


def find(db, row, identity):
    frame = db.scalar(_frames(row).where(SpotFrame.id == str(identity)))
    if not frame:
        raise HTTPException(404, '未找到这张抽查画面。')
    return frame


def pending_counts(db, workspace, scopes):
    if not scopes:
        return {}
    return dict(db.execute(select(SpotFrame.scope,func.count(SpotFrame.id)).where(
        SpotFrame.workspace_id == workspace, SpotFrame.scope.in_(list(scopes)),
        SpotFrame.label.is_(None)).group_by(SpotFrame.scope)).all())


def _next_alarm(db, row, grant, at):
    # Related in time only. Never assign a task or count it as a hit.
    from .fire_review import FireFrame, _scope
    from .industry_automation import IndustryAlarm
    stamp = db.scalar(select(func.min(IndustryAlarm.created_at)).join(
        FireFrame, FireFrame.signal == IndustryAlarm.signal_id).where(
        IndustryAlarm.workspace_id == row.workspace_id, IndustryAlarm.release_id == grant.release_id,
        FireFrame.workspace_id == row.workspace_id, FireFrame.scope == _scope(row),
        FireFrame.observed >= at, FireFrame.observed <= at+timedelta(minutes=10),
        IndustryAlarm.created_at.between(at, at+timedelta(minutes=10))))
    return stamp


def listing(db, row, grant, view, offset):
    query = _frames(row)
    counts = dict(db.execute(query.with_only_columns(SpotFrame.label, func.count(SpotFrame.id))
                             .group_by(SpotFrame.label)).all())
    pending = counts.get(None, 0)
    policy = _policy(db, row)
    info = dict(token=consent(row), until=policy['until'] if policy else None,
                full=pending >= MAX_PENDING, failed=bool(row.data.get('sample_error')),
                smoke=counts.get('smoke',0), clear=counts.get('clear',0), unsure=counts.get('uncertain',0))
    fields = dict(spot=pending, checked=sum(counts.values())-pending, sampling=info)
    if view in ('spot','checked','missed'):
        frames = []
        filtered = query.where({'spot':SpotFrame.label.is_(None), 'checked':SpotFrame.label.is_not(None),
                                'missed':SpotFrame.label=='smoke'}[view])
        for f in db.scalars(filtered.order_by(SpotFrame.observed.desc(),SpotFrame.id).offset(offset).limit(20)):
            frames.append(dict(id=f.id, at=f.observed, subject=grant.data['subject'], label=f.label,
                               **({'region':f.data['region']} if f.data.get('region') else {}),
                               spot=True, next_alarm=_next_alarm(db,row,grant,f.observed) if f.label=='smoke' else None,
                               window_closed=now() >= f.observed+timedelta(minutes=10)))
        fields['frames'] = frames
    fields['missed'] = info['smoke']
    return fields


def challenge(db, row, candidate, *, verify=False):
    """Independent veto only. No sample can supply training or release credit."""
    if not candidate:
        return None
    from .fire_learning import credit, predict, validate_mark
    query = _frames(row).where(SpotFrame.label.in_(['smoke','clear']))
    if verify:
        query = query.options(undefer(SpotFrame.image))
    report = dict(smoke=0, clear=0, found=0, false=0, skipped=0)
    for f in db.scalars(query.execution_options(yield_per=8)):
        if verify:
            original(f)
        if f.data.get('integrity') != _integrity(f):
            raise HTTPException(409, '无法核对抽查记录。')
        try:
            validate_mark(f)
            if f.data['features'].get('secondary_score') is None:
                report['skipped'] += 1
                continue
            added = predict(candidate['model'], f.data['features'])['follow_up']
            if added:
                credit(report,f)
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            raise HTTPException(409, '抽查资料与当前机位不符。') from exc
        report[f.label] += 1
    return report
