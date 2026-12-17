"""Auditable, site-limited trials of human-reviewed reminders. No execution grants."""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID
import re
import unicodedata

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, StrictBool, StringConstraints, model_validator
from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .contracts import Contract, digest
from .industry_automation import IndustryWork
from .industry_objects import visible, _valid
from .industry_preview import load_app
from .industry_task_models import IndustryObjectRecord, IndustryTask
from .models import Base, Membership, Row, Scoped, User, now, uid
from .services import audit
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps/{app_id}/improvements')
_AGENTS = {'业务智能体': 'business', '多模感知智能体': 'perception', '数据管理智能体': 'data'}
_DAYS = 7
_LIMIT = 5
_CHINA = timezone(timedelta(hours=8))
_ID = re.compile(r'(?i)(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{32,})')


class IndustryImprovement(Row, Scoped, Base):
    """Append-only commands, serialized with task creation and version changes."""
    __tablename__ = 'industry_improvements'
    __table_args__ = (
        UniqueConstraint('workspace_id', 'app_id', 'request_id'),
        UniqueConstraint('proposal_id', 'version'),
        Index('ix_industry_improvement_release', 'workspace_id', 'app_id', 'release_id', 'task_id'),
    )
    app_id: Mapped[str] = mapped_column(ForeignKey('domain_instances.id'))
    release_id: Mapped[str] = mapped_column(ForeignKey('domain_instance_releases.id'))
    business_key: Mapped[str] = mapped_column(String(40))
    subject: Mapped[str] = mapped_column(String(300))
    task_id: Mapped[str] = mapped_column(ForeignKey('industry_tasks.id'))
    actor_id: Mapped[str] = mapped_column(ForeignKey('users.id'))
    proposal_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    action: Mapped[str] = mapped_column(String(16))
    request_id: Mapped[str] = mapped_column(String(36))
    request_hash: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict] = mapped_column(JSONB)


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern=r'^[^\x00-\x08\x0b-\x1f]+$')]
Agent = Literal['business', 'perception', 'data']
Pin = Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]


class Command(Contract):
    request_id: UUID
    release: int = Field(strict=True, ge=1)
    reason: Text


class Propose(Command):
    action: Literal['propose']
    task_id: UUID
    case_token: Pin
    agent: Agent
    advice: Text = Field(max_length=160)
    trial_subject: Text


class Revision(Command):
    id: UUID
    version: int = Field(strict=True, ge=1)


class Decision(Revision):
    action: Literal['approve', 'reject', 'pause', 'resume', 'rollback']


class Measurement(Contract):
    miss: StrictBool
    false_alarm: StrictBool
    minutes: float = Field(strict=True, ge=0, le=525600, allow_inf_nan=False)
    seconds: int = Field(strict=True, ge=0, le=31536000)
    cost: float = Field(strict=True, ge=0, le=10000000, allow_inf_nan=False)

    @model_validator(mode='after')
    def single_outcome(self):
        if self.miss and self.false_alarm:
            raise ValueError('同一事件不能同时标注为漏检和误报。')
        return self


class Evaluate(Revision):
    action: Literal['evaluate']
    task_id: UUID
    case_token: Pin
    baseline: Measurement
    candidate: Measurement


def _need(condition, message, status=409):
    if not condition:
        raise HTTPException(status, message)


def _key(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def _label(text):
    return _ID.sub('相关记录', text)


def _base(model, p, app):
    return select(model).filter_by(workspace_id=p.workspace_id, app_id=app['id'], release_id=app['release_id'])


def _cases(db, p, app, requested=None):
    t, record = IndustryTask, IndustryObjectRecord
    query = select(t, record).outerjoin(record, (record.task_id == t.id) &
        (record.workspace_id == t.workspace_id) & (record.app_id == t.app_id)).where(
        t.workspace_id == p.workspace_id, t.app_id == app['id'], t.release_id == app['release_id'],
        t.status == 'completed')
    if requested is not None:
        query = query.where(t.id.in_(requested))
    businesses = {b['key']: b['name'] for b in app['businesses']}
    cases = {}
    for task, dossier in db.execute(query.order_by(t.completed_at.desc(), t.id)):
        if not visible(app, p, task.business_key) or not task.history:
            continue
        last = task.history[-1]
        if not last.get('user_id') or last.get('agent'):
            continue
        latest = dossier.revisions[-1] if dossier and dossier.revisions else None
        if latest and not _valid(latest):
            continue
        agents = sorted({_AGENTS[r['agent']] for r in task.history if r.get('agent') in _AGENTS})
        if not agents:
            continue
        evidence = []
        returned = [r['note'] for r in task.history if r.get('returned_to') and r.get('note')]
        if returned:
            evidence.append('退回原因　' + returned[-1][:160])
        if latest and latest.get('reason'):
            evidence.append('复核依据　' + latest['reason'][:160])
        evidence.append((latest or last)['note'][:300])
        pin = digest(dict(release=task.release_id, task=task.id, history=task.history,
                          title=task.title, subject=task.subject, latest=latest))
        view = dict(id=task.id, title=_label(task.title), subject=_label(task.subject),
                    business=businesses[task.business_key], at=task.completed_at.astimezone(timezone.utc).isoformat(),
                    agents=agents, evidence=_label(' · '.join(evidence)), token=pin)
        cases[task.id] = dict(public=view, key=task.business_key, subject=task.subject,
                              root=dossier.root_id if dossier else task.id,
                              day=task.created_at.astimezone(_CHINA).date(),
                              exposed={r['improvement']['agent'] for r in task.history if r.get('improvement')})
    return cases


def _groups(db, p, app, row=None):
    query = _base(IndustryImprovement, p, app)
    if row is not None:
        query = query.filter_by(business_key=row.business_key, subject=row.subject)
    groups = {}
    for event in db.scalars(query.order_by(IndustryImprovement.created_at, IndustryImprovement.version)):
        if visible(app, p, event.business_key):
            groups.setdefault(event.proposal_id, []).append(event)
    for events in groups.values():
        events.sort(key=lambda e: e.version)
    return groups


def _members(db, p, app, groups):
    actors = {event.actor_id for events in groups.values() for event in events}
    if not actors:
        return {}
    participants = {r['user_id'] for r in app['roles'].values()}
    rows = db.execute(select(User.id, Membership.role).join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == p.workspace_id, User.active.is_(True), User.id.in_(actors)))
    return {key: role for key, role in rows if role == 'admin' or (role == 'operator' and key in participants)}


def _uses(db, p, app, groups):
    if not groups:
        return {}
    jobs = _base(IndustryWork, p, app).filter_by(state='complete').where(
        IndustryWork.receipt['improvement']['proposal'].as_string().in_(groups.keys()))
    used = {}
    for work in db.scalars(jobs):
        used.setdefault(work.receipt['improvement']['proposal'], set()).add(work.task_id)
    return used


def _change(event):
    metrics = event.data['baseline']
    deltas = [event.data['candidate'][k] - v for k, v in metrics.items()]
    return 'worse' if max(deltas) > 0 else 'better' if min(deltas) < 0 else 'unchanged'


def _source(events, members, cases):
    for event in events:
        if event.action in ('propose', 'evaluate'):
            case = cases.get(event.data['case'])
            if not case or case['public']['token'] != event.data['pin']:
                return False
            if event.actor_id not in members:
                return False
        if event.action in ('approve', 'resume') and members.get(event.actor_id) != 'admin':
            return False
    return True


def _status(events, members, cases, at):
    state, start, until = 'pending', None, None
    for event in events[1:]:
        if event.action == 'evaluate':
            if event.data['phase'] == 'trial' and _change(event) == 'worse':
                return 'rolled_back', '试用对照有指标变差，已自动回退。', None, until
            continue
        state = {'approve': 'active', 'resume': 'active', 'pause': 'paused',
                 'rollback': 'rolled_back', 'reject': 'rejected'}[event.action]
        if state == 'active':
            start = event.created_at
            until = until or start + timedelta(days=_DAYS)
    if state in ('rejected', 'rolled_back'):
        return state, '已退回' if state == 'rejected' else '已回退', None, until
    if not _source(events, members, cases):
        return 'superseded', '复核意见或授权有变，请依据最新记录重新提出。', None, until
    if until and at >= until:
        return 'expired', '试用到期，后续任务按原方式办理。', None, until
    if state == 'paused':
        return state, '已暂停，新任务按原方式办理。', None, until
    if state == 'active':
        return state, '仅在指定对象的新任务中提示。', start, until
    holdout = [_change(event) for event in events if event.action == 'evaluate']
    if 'worse' in holdout:
        note = '独立对照有指标变差，请退回修改。'
    elif 'better' in holdout:
        note = '已记录独立对照，须由提议人以外的管理员审批。'
    else:
        note = '需另一人对照不同地点的同类任务，各项不变差且至少一项改善。'
    return state, note, None, None


def _eligible(events, cases, used, phase):
    first = events[0]
    source = cases[first.task_id]
    agent = first.data['agent']
    checked = [e.data['case'] for e in events if e.action == 'evaluate']
    groups = {(_key(cases[k]['subject']), cases[k]['day']) for k in checked}
    for key, case in cases.items():
        if (key in checked or key == first.task_id or case['key'] != first.business_key
                or agent not in case['public']['agents']):
            continue
        # Holdouts are independent site-day groups. Monitor every exposed
        # task, including repeat visits where a later regression may occur.
        if phase == 'holdout':
            if ((_key(case['subject']), case['day']) in groups or
                    case['root'] == source['root'] or _key(case['subject']) == _key(source['subject'])
                    or agent in case['exposed']):
                continue
        elif key not in used:
            continue
        yield key


def _check(event):
    data = event.data
    return dict(task_id=data['case'], title=data['title'], subject=data['subject'],
                reason=data['reason'], phase=data['phase'], result=_change(event),
                baseline=data['baseline'], candidate=data['candidate'], at=event.created_at.astimezone(timezone.utc).isoformat())


def _item(p, events, cases, members, used, at):
    first, latest = events[0], events[-1]
    state, notice, _, until = _status(events, members, cases, at)
    actions, eligible = [], []
    phase = 'holdout' if state == 'pending' else 'trial'
    mine = p.user_id == first.actor_id
    admin = p.role == 'admin'
    checks = [_check(event) for event in events if event.action == 'evaluate']
    if state in ('pending', 'active', 'paused') and not mine:
        eligible = list(_eligible(events, cases, used, phase))
        if eligible:
            actions.append('evaluate')
    if state == 'pending':
        if admin and not mine:
            if (any(c['result'] == 'better' for c in checks) and
                    not any(c['result'] == 'worse' for c in checks)):
                actions.append('approve')
            actions.append('reject')
        if mine:
            notice = '已提交，等待其他人员独立对照和审核。'
        elif not eligible and not checks:
            notice = '暂无不同地点的同类归档任务可供对照。'
    if state in ('active', 'paused') and (admin or mine):
        if state == 'active':
            actions.append('pause')
        elif admin and not mine and len(used) < _LIMIT:
            actions.append('resume')
        actions.append('rollback')
    if state == 'active' and len(used) >= _LIMIT:
        notice = '已达试用上限，不再增加任务。请复核试用结果。'
    return dict(id=first.proposal_id, version=latest.version, state=state, notice=notice,
                business=first.data['business'], title=first.data['title'], task_id=first.task_id,
                subject=first.data['subject'], trial_subject=first.subject, agent=first.data['agent'],
                advice=first.data['advice'], reason=first.data['reason'], checks=checks, actions=actions,
                decisions=[dict(action=e.action, reason=e.data['reason'], at=e.created_at.astimezone(timezone.utc).isoformat())
                           for e in events[1:] if e.action != 'evaluate'],
                until=until.astimezone(timezone.utc).isoformat() if until else None, count=len(used), eligible=eligible)


def _snapshot(db, p, app):
    _need(app.get('execution') == 'agents', '请先启用智能体办理。')
    groups, cases = _groups(db, p, app), _cases(db, p, app)
    members, uses, at = _members(db, p, app, groups), _uses(db, p, app, groups), now()
    items = [_item(p, events, cases, members, uses.get(key, set()), at)
             for key, events in reversed(groups.items())]
    return dict(release=app['release_number'], cases=[case['public'] for case in cases.values()],
                items=items), cases, groups


@router.get('')
def overview(app_id: str, p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return _snapshot(db, p, load_app(db, p, app_id))[0]


@router.post('')
def change(app_id: str, body: Annotated[Propose | Evaluate | Decision, Field(discriminator='action')],
           p: P, db: DB, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    app = load_app(db, p, app_id, for_write=True)
    _need(body.release == app.get('release_number'), '应用版本已变化，请重新核对。')
    request = str(body.request_id)
    signature = digest(body.model_dump(mode='json'))
    receipt = db.scalar(select(IndustryImprovement).filter_by(workspace_id=p.workspace_id,
                        app_id=app_id, request_id=request))
    if receipt:
        _need(receipt.release_id == app['release_id'] and receipt.actor_id == p.user_id and
              receipt.request_hash == signature, '此操作已用于其他记录，请重新核对。')
        return _snapshot(db, p, app)[0]
    screen, cases, groups = _snapshot(db, p, app)
    data = dict(reason=body.reason)
    _need(not _ID.search(body.reason), '请直接填写复核依据。', 422)
    if isinstance(body, (Propose, Evaluate)):
        case_id = str(body.task_id)
        case = cases.get(case_id)
        _need(case, '请重新选择已核实的归档任务。', 404)
        info = case['public']
        _need(body.case_token == info['token'], '归档依据已更新，请重新核对。')
        data.update(case=case_id, pin=body.case_token, title=info['title'], subject=info['subject'])
    if isinstance(body, Propose):
        _need(body.agent in info['agents'], '该任务没有所选智能体的办理记录。', 422)
        _need(not _ID.search(body.advice) and not _ID.search(body.trial_subject),
              '请填写可辨认的对象名称和核对事项。', 422)
        identity, source, business, subject = uid(), case_id, case['key'], body.trial_subject
        data.update(advice=body.advice, agent=body.agent, business=info['business'])
        version = 1
    else:
        identity = str(body.id)
        item = next((i for i in screen['items'] if i['id'] == identity), None)
        _need(item, '没有可用的改进建议。', 404)
        _need(body.version == item['version'], '建议已更新，请重新核对。')
        first = groups[identity][0]
        source, business, subject = first.task_id, first.business_key, first.subject
        version = body.version + 1
        if body.action in ('approve', 'resume', 'reject'):
            _need(p.role == 'admin' and p.user_id != first.actor_id, '请由申请人以外的管理员审核。', 403)
        if body.action == 'evaluate':
            _need(p.user_id != first.actor_id, '请由其他人员独立对照。', 403)
            _need(case_id in item['eligible'], '请选择未重复的独立对照任务或已实际试用的任务。')
            data.update(baseline=body.baseline.model_dump(), candidate=body.candidate.model_dump(),
                        phase='holdout' if item['state'] == 'pending' else 'trial')
        _need(body.action in item['actions'], '当前状态或对照结果不支持此操作。')
    if body.action in ('propose', 'approve', 'resume'):
        agent = body.agent if isinstance(body, Propose) else item['agent']
        # Multiple alternatives may be compared, but only one may take effect.
        for other in screen['items']:
            if (other['id'] == identity or other['agent'] != agent or
                    groups[other['id']][0].business_key != business or
                    _key(other['trial_subject']) != _key(subject)):
                continue
            _need(other['state'] not in ('active', 'paused'), '同一对象已有试用，请先核对原建议。')
            if body.action == 'propose':
                _need(other['state'] != 'pending' or other['advice'] != data['advice'],
                      '同一对象已有相同建议待审。')
    event = IndustryImprovement(workspace_id=p.workspace_id, app_id=app_id, release_id=app['release_id'],
        task_id=source, business_key=business, subject=subject, actor_id=p.user_id,
        proposal_id=identity, version=version, action=body.action, request_id=request,
        request_hash=signature, data=data)
    db.add(event)
    db.flush()
    automatic = body.action == 'evaluate' and data['phase'] == 'trial' and _change(event) == 'worse'
    audit(db, p, 'industry.improvement.' + body.action, identity,
          dict(release=app['release_id'], version=version, task_id=source,
               content=digest(data), automatic_rollback=automatic))
    result = _snapshot(db, p, app)[0]
    db.commit()
    return result


def reminder(db, p, app, row, agent):
    """Read only under the same application lock used for claims and approval.

    No change to task routing or machine findings. This local reminder is
    separate from the note that later agents use as observations.
    """
    if app.get('active_release_id', app['release_id']) != app['release_id']:
        return None
    groups = {key: events for key, events in _groups(db, p, app, row).items()
              if events[0].data['agent'] == _AGENTS.get(agent) and events[0].created_at <= row.created_at}
    if not groups:
        return None
    requested = {e.data['case'] for events in groups.values() for e in events if 'case' in e.data}
    cases = _cases(db, p, app, requested)
    members, uses, at = _members(db, p, app, groups), _uses(db, p, app, groups), now()
    for key, events in groups.items():
        state, _, start, _ = _status(events, members, cases, at)
        if state != 'active' or not start or row.created_at < start:
            continue
        used = uses.get(key, set())
        if len(used) >= _LIMIT or row.id in used:
            continue
        data = events[0].data
        return (dict(agent=data['agent'], advice=data['advice']),
                dict(proposal=key, version=events[-1].version, advice_hash=digest(data['advice'])))
    return None
