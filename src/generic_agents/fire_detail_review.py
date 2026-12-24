"""Same-exposure review. Never write a signal, a dispatch, or a training example."""
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import time

from fastapi import HTTPException
from PIL import Image
from sqlalchemy import DateTime, LargeBinary, String, UniqueConstraint, func, select, text
from sqlalchemy.orm import Mapped, mapped_column, Session

from .contracts import digest
from .db import engine
from .fire_frame_detail import MAX_BYTES, PNG
from .fire_notice import marker
from .fire_sampling import hide_suggestions, SpotFrame
from .fire_video_quality import supported
from .models import Audit, Base, Payload, Row, Scoped, VideoReadReservation
from .services import audit, scoped
from .video_read_boundary import checked


class Detail(Row, Scoped, Payload, Base):
    __tablename__ = 'industry_fire_exposure_pairs'
    __table_args__ = (UniqueConstraint('activation', 'sha'),)
    activation: Mapped[str] = mapped_column(String(64), index=True)
    observed: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sha: Mapped[str] = mapped_column(String(64), index=True)
    linked: Mapped[str | None] = mapped_column(String(36), unique=True)
    original: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    high: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    label: Mapped[str | None] = mapped_column(String(16))


def _pairs(row, grant):
    return select(Detail).filter_by(workspace_id=row.workspace_id, activation=marker(row, grant))


def _stamp(pair):
    return digest([pair.workspace_id, pair.id, pair.activation, pair.observed.timestamp(),
                   pair.sha, pair.linked, pair.data['capture']])


def _check(db, p, row, grant, pair):
    from .industry_video import consent_matches, CONTINUOUS_SECONDS
    source = pair.data['capture']
    ticket = checked(scoped(db, VideoReadReservation, source['receipt'], p))
    request = ticket.data['receipt']['request']
    seconds = request['seconds']
    if (pair.activation != marker(row, grant) or not row.enabled or not row.data.get('continuous')
            or not row.data.get('activation')
            or ticket.actor_id != row.actor_id or ticket.channel_id != row.channel_id
            or ticket.source_key != row.data['endpoint'] or not ticket.request_key.startswith('watch:')
            or request['mode'] != 'automatic' or not consent_matches(row, grant, ticket.data['receipt']['authority'])
            or not 0 < seconds <= min(CONTINUOUS_SECONDS, row.data['continuous_seconds'])
            or not ticket.created_at <= pair.observed < ticket.created_at+timedelta(seconds=seconds)
            or not grant.enabled_at <= pair.observed or not 1 <= source['batch'] <= 1+seconds*4
            or source['watch'] != pair.activation or not _compact(source['primary'], source['detail'])):
        raise HTTPException(409, '画面来源已变化，请刷新后核对。')


def _compact(primary, detail):
    return supported(primary, detail) and all(
        (x2-x1)*(y2-y1) < .15 for x1,y1,x2,y2 in (primary['box'], detail['box']))


def _size(raw, *, lossless=False):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError('Invalid photo size')
    with Image.open(BytesIO(raw)) as image:
        if (image.format != ('PNG' if lossless else 'JPEG')
                or image.width > 1280 or image.height > 720
                or (lossless and (image.mode != 'RGB' or image.info or image.n_frames != 1))):
            raise ValueError('Invalid photo format')
        image.load()
        # PNG text chunks can also occur after the pixel data.
        if lossless and image.info:
            raise ValueError('Invalid photo format')
        return image.size


def _linked(pair, frame):
    from .fire_hints import validate
    validate(frame)
    origin = frame.data.get('pair_source')
    return (frame.id == pair.linked and frame.observed == pair.observed and frame.data['sha'] == pair.sha
            and frame.task_id is None and origin is not None
            and all(origin[k] == pair.data['capture'][k] for k in ('watch', 'receipt', 'batch', 'clock')))


def _seal(db, p, row, grant, pair):
    """Row lock on the watch serializes offers across leases and human decisions."""
    from .fire_review import FireFrame, _scope
    from .smoke_sequence import _aligned
    from .industry_video_worker import _reported
    from .industry_camera_reports import lock_photos
    if not lock_photos(db, p, [pair.sha], wait=False):
        return False
    if (hide_suggestions(row, pair.observed) or
            db.scalar(select(SpotFrame.id).filter_by(workspace_id=p.workspace_id, sha=pair.sha).limit(1))):
        return False
    _check(db, p, row, grant, pair)
    source = pair.data['capture']
    pairs = _pairs(row, grant)
    since = pair.observed - timedelta(seconds=180)
    if (db.scalar(pairs.where(Detail.sha == pair.sha).with_only_columns(Detail.id))
            or db.scalar(select(Audit.id).filter_by(workspace_id=p.workspace_id, action='industry.video.frame')
                         .where(Audit.created_at >= since, Audit.data['alarm_watch'].as_string() == pair.activation)
                         .limit(1))):
        return False
    for earlier in db.scalars(pairs.where(Detail.observed >= since)):
        if _aligned(earlier.data['capture']['detail']['box'], source['detail']['box'], .5):
            return False
    # An older JPEG with the same digest, or another exposure in this batch,
    # cannot stand in for this exact shot.
    frames = select(FireFrame).filter_by(workspace_id=p.workspace_id, scope=_scope(row))
    match = db.scalar(frames.where((FireFrame.observed == pair.observed) |
                      (FireFrame.data['sha'].as_string() == pair.sha)).limit(1))
    if match:
        pair.linked = match.id
        if (match.label or not match.data.get('hint') or not _linked(pair, match)
                or match.data['features']['smoke_probability'] != source['primary']['primary']):
            return False
        pair.original = None
    elif (_reported(db, p, [pair.sha]) or db.scalar(select(Detail.id)
            .filter_by(workspace_id=p.workspace_id, sha=pair.sha)
            .where(Detail.observed >= pair.observed - timedelta(days=1)).limit(1))
          or db.scalar(pairs.filter_by(linked=None, label=None).with_only_columns(func.count(Detail.id))) >= 20):
        return False
    db.add(pair)
    db.flush()
    audit(db, p, 'industry.video.exposure', pair.id, {'stamp': _stamp(pair)})
    return True


def prepare(p, identity, lease, receipt, node, activation, serial, deadline, inspector):
    """Only immutable identity and the selected exposure cross the asynchronous boundary."""
    def save(stamp, media, original, primary, high, candidate):
        from .industry_video_worker import _authorized_read, recheck
        pts, ordinal = media
        lossless = bool(high and high.startswith(PNG))
        requested = getattr(inspector, 'lossless', False) is True
        if (type(pts) is not int or type(ordinal) is not int or ordinal <= 0
                or (lossless and not requested) or not _compact(primary, candidate)
                or original == high or _size(original) != _size(high, lossless=lossless)):
            return False
        capture = dict(watch=activation, receipt=receipt, batch=serial, clock=dict(pts_us=pts, ordinal=ordinal),
                       primary=primary, detail=candidate, high_sha=sha256(high).hexdigest())
        if requested:
            capture['detail_format'] = 'png' if lossless else 'jpeg_fallback'
        pair = Detail(workspace_id=p.workspace_id, activation=activation, observed=stamp,
                      sha=sha256(original).hexdigest(), original=original, high=high, data={'capture':capture})
        with Session(engine()) as db:
            db.execute(text("SET LOCAL lock_timeout = '120ms'"))
            db.execute(text("SET LOCAL statement_timeout = '350ms'"))
            row, grant, _, _, _ = _authorized_read(db, p, identity, lease, receipt, node)
            if (row.data.get('segment_batch') != serial or row.data.get('requested') or recheck.pending(row.data)
                    or (row.data.get('sent') or {}).get('alarm') or (row.data.get('capture') or {}).get('receipt') != receipt
                    or inspector.closed or time.monotonic() >= deadline):
                return False
            if _seal(db, p, row, grant, pair) and not inspector.closed and time.monotonic() < deadline:
                db.commit()
                return True
        return False
    return save

def _verified(db, p, row, grant, pair):
    try:
        seal = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id, actor_id=row.actor_id,
                         action='industry.video.exposure', object_id=pair.id))
        if not seal or seal.data['stamp'] != _stamp(pair):
            raise ValueError
        _check(db, p, row, grant, pair)
        if pair.label is not None:
            decision = db.scalar(select(Audit).filter_by(workspace_id=p.workspace_id,
                                 action='industry.fire.review', object_id=pair.data['decision']))
            if (not decision or decision.data['action'] != 'detail_label'
                    or decision.data['frame'] != pair.id or decision.data['detail_version'] != pair.version
                    or decision.data['label'] != pair.label or decision.data['region'] != pair.data['region']):
                raise ValueError
        elif pair.version != 1 or 'decision' in pair.data:
            raise ValueError
        return pair.data['capture']
    except (TypeError, ValueError, AttributeError, KeyError, IndexError, OverflowError):
        raise HTTPException(409, '无法核对这组画面，请恢复原记录。') from None


def read(db, p, row, grant, identity):
    from .fire_hints import load
    pair = db.scalar(_pairs(row, grant).filter_by(id=str(identity)))
    if not pair:
        raise HTTPException(404, '未找到这组画面。')
    source = _verified(db, p, row, grant, pair)
    raw = pair.original
    if pair.linked:
        frame, (_, raw) = load(db, p, row, grant, pair.linked)
        if not _linked(pair, frame):
            raise HTTPException(409, '补查原图已变化，请重新核对。')
    if (not raw or sha256(raw).hexdigest() != pair.sha or not pair.high
            or source.get('detail_format') not in (None, 'png', 'jpeg_fallback')
            or (source.get('detail_format') == 'png') != pair.high.startswith(PNG)
            or sha256(pair.high).hexdigest() != source['high_sha']):
        raise HTTPException(409, '无法核对原图，请恢复原画面。')
    return pair, raw


def decide(db, p, row, grant, body):
    if not body.frame_id or not body.label or body.consent:
        raise HTTPException(422, '请选择画面和复核结论。')
    pair, _ = read(db, p, row, grant, body.frame_id)
    if pair.linked or pair.version != (body.detail_version or 1):
        raise HTTPException(409, '请刷新后核对这张画面的处理进度。')
    pair.version += 1
    pair.label = body.label
    pair.data = {**pair.data, 'region': body.region, 'decision': str(body.request_id)}
    return pair.version


def pending(db, workspace, activations):
    if not activations:
        return {}
    return dict(db.execute(select(Detail.activation, func.count(Detail.id))
                .where(Detail.workspace_id == workspace, Detail.linked.is_(None),
                       Detail.label.is_(None), Detail.activation.in_(activations)).group_by(Detail.activation)).all())


def listing(db, p, row, grant, view, offset, extra):
    pairs = _pairs(row, grant)
    standalone = pairs.filter_by(linked=None)
    counts = dict(db.execute(standalone.with_only_columns(Detail.label.is_(None), func.count(Detail.id))
                             .group_by(Detail.label.is_(None))).all())
    extra.update(detail=counts.get(True, 0), detail_done=counts.get(False, 0))
    if view in ('detail', 'detail_done'):
        waiting = view == 'detail'
        query = standalone.where(Detail.label.is_(None) if waiting else Detail.label.is_not(None))
        extra['frames'] = []
        for pair in db.scalars(query.order_by(Detail.observed.desc(), Detail.id).offset(offset).limit(20)):
            item = dict(id=pair.id, detail_id=pair.id, detail=True, at=pair.observed,
                        subject=grant.data['subject'], label=None, detail_version=pair.version)
            extra['frames'].append(item)
            try:
                source = _verified(db, p, row, grant, pair)
            except HTTPException:
                continue
            item['label'] = pair.label
            if source.get('detail_format') == 'png':
                item['detail_lossless'] = True
            if waiting:
                item['review_cue'] = source['detail']['box']
            elif pair.data.get('region'):
                item['region'] = pair.data['region']
    elif view in ('hints', 'examined', 'confirmed') and extra.get('frames'):
        items = {item['id']: item for item in extra['frames']}
        for pair in db.scalars(pairs.where(Detail.linked.in_(tuple(items)))):
            item = items[pair.linked]
            try:
                source = _verified(db, p, row, grant, pair)
            except HTTPException:
                continue
            if item['at'] == pair.observed:
                item['detail_id'] = pair.id
                if source.get('detail_format') == 'png':
                    item['detail_lossless'] = True
                if view == 'hints':
                    item.setdefault('review_cue', source['detail']['box'])
