"""Personal, manual walkthrough of one reviewed text proposal.

Nothing here creates or updates a release, workflow task, device request, job,
approval or capability. A branch choice is the tester's input, never a receipt.
"""
from collections import Counter
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Response
from pydantic import Field
from sqlalchemy import inspect, select

from .contracts import Contract, digest
from .db import session
from .document_parsers import ParseProblem, parse_document
from .evidence import evidence_bytes
from .models import SetupDraft, SetupMaterial, SetupRevision, now, uid
from .security import Principal, authenticated, require
from .services import audit, scoped
from .setup_content_review import FIELD, _lock_actor, _reviewable, _review_source_ids, _signature
from .setup_trial_models import CandidateTrial

P = Annotated[Principal, Depends(authenticated)]
DB = Annotated[object, Depends(session)]
STALE = '流程、资料或核对状态已变化，请返回业务与流程重新核对。'
MOVED = '试办进度已更新，请重新读取，原记录已保留。'


class TrialCommand(Contract):
    revision: int = Field(strict=True, ge=1, le=2147483647)
    request_id: UUID
    action: Literal['start', 'save', 'advance']
    version: int = Field(strict=True, ge=0)
    trial_id: UUID | None = None
    step_id: str | None = Field(default=None, min_length=1, max_length=256)
    note: str = Field(default='', max_length=2000, pattern='^[^\\x00]*$')
    condition_met: bool | None = Field(default=None, strict=True)


def _need(ok, reason=STALE, status=409):
    if not ok:
        raise HTTPException(status, reason)


def _selected(config, key):
    matches = [(name, f) for name, f in config.get('flows', {}).items() if f.get('candidateKey') == key]
    _need(len(matches) == 1)
    name, flow = matches[0]
    review = flow.get(FIELD)
    _need(_reviewable(flow) and flow.get('candidateBasisHash') and isinstance(review, dict),
          '请先核对并确认这项业务的文字草案。')
    _need(review.get('business') == name and review.get('actor_id') and review.get('confirmedAt')
          and review.get('signature') == _signature(config, flow, name))
    _need(any(item == name or isinstance(item, dict) and item.get('name') == name
              for item in config.get('businesses', [])))
    return name, flow


def _scope(db, actor, key, revision):
    require(actor, 'admin', 'operator')
    _need(inspect(db.connection()).has_table(CandidateTrial.__tablename__),
          '试办存储尚未启用，请联系管理员。', 503)
    # All operations use a consistent draft -> membership -> material -> trial
    # lock order. The draft also serializes simultaneous first-time requests.
    draft = db.scalar(select(SetupDraft).where(SetupDraft.workspace_id == actor.workspace_id)
                      .with_for_update().execution_options(populate_existing=True))
    _need(draft is not None)
    _lock_actor(db, actor)
    config = draft.data
    name, flow = _selected(config, key)
    if revision != draft.version:
        old = db.scalar(select(SetupRevision).where(
            SetupRevision.workspace_id == actor.workspace_id,
            SetupRevision.draft_id == draft.id, SetupRevision.version == revision))
        _need(old is not None and _selected(old.data, key)[1][FIELD] == flow[FIELD])
    from .setup_business_candidates import validate_bundle
    bundle = validate_bundle(config.get('businessCandidates'))
    pin = bundle.material
    _need(bundle.origin == 'local_summary' and any(item.key == key for item in bundle.candidates)
          and pin.engine in ('native-docx-v1', 'native-text-v1'),
          '仅支持从本地文档正文中提取并已确认的业务。')
    _need(_review_source_ids(flow) == {pin.id}
          and all(not part.get('candidateUnresolvedSources') for part in (flow, *flow['steps'])),
          '原文依据尚未核对完整。')
    refs = [m for m in config.get('materials', []) if m.get('id') == pin.id]
    _need(len(refs) == 1 and not refs[0].get('archived')
          and refs[0].get('version') == pin.version and refs[0].get('hash') == pin.hash)
    material = scoped(db, SetupMaterial, pin.id, actor, True)
    _need(not material.archived and material.version == pin.version and material.sha256 == pin.hash
          and material.data.get('engine') == pin.engine and material.status == pin.status
          and (pin.status == 'parsed' or pin.status == 'needs_input' and pin.engine == 'native-docx-v1'))
    evidence, content = evidence_bytes(db, actor, material.evidence_id)
    _need(evidence.sha256 == pin.hash)
    binding = digest({'review': flow[FIELD], 'material': pin.model_dump(),
                      'evidence': evidence.id, 'blocks': digest(material.data.get('blocks', []))})
    trial = db.scalar(select(CandidateTrial).where(
        CandidateTrial.workspace_id == actor.workspace_id, CandidateTrial.actor_id == actor.user_id,
        CandidateTrial.candidate_key == key, CandidateTrial.basis_hash == binding).with_for_update())
    return draft.version, name, flow, material, content, binding, trial


def _verify_reading(flow, material, content):
    """At creation re-parse the original; the resulting pin is rechecked at every read/write."""
    try:
        original = parse_document(content, material.name)
        _need(original['blocks'] == material.data.get('blocks'))
        if original['engine'] == 'native-docx-v1':
            from .native_report_reading import read_docx_visible_v2
            accepted = read_docx_visible_v2(content)['blocks']
        else:
            accepted = original['blocks']
    except ParseProblem:
        raise HTTPException(409, '原件正文或修订内容暂时无法核实，请核对原件。') from None
    # XML indices can differ after revision normalization. Match the entire
    # paragraph in both views, not a fuzzy phrase or guessed page offset.
    current = {b['id']: b['text'] for b in original['blocks']}
    counts = Counter(current.values())
    visible = Counter(b['text'] for b in accepted)
    found = False
    for part in (flow, *flow['steps']):
        for cite in part.get('citations', []):
            text = current.get(cite['block_id'])
            _need(text and counts[text] == visible[text] == 1 and cite['quote'].strip()
                  and text.count(cite['quote']) == 1 and cite['material_id'] == material.id,
                  '引用的段落在原件和修订正文中不一致或不唯一，请重新核对。')
            found = True
    _need(found, '没有可核实的原文依据，请补充后再试办。')


def _edges(steps):
    ids = [s.get('id') for s in steps]
    _need(len(set(ids)) == len(ids) and all(isinstance(i, str) and i.strip()
          and len(i) <= 256 and i not in ('auto', 'end') for i in ids), '流程步骤需要整理后再试办。')
    edges = {}
    for i, step in enumerate(steps):
        choices = [(None, step.get('nextId') or 'auto')]
        if step.get('condition', '').strip():
            choices = [(True, choices[0][1]), (False, step.get('elseId') or 'end')]
        for choice, dest in choices:
            if dest == 'auto':
                dest = ids[i+1] if i+1 < len(ids) else 'end'
            _need(dest == 'end' or dest in ids and dest != step['id'], '请补充正确的下一步骤。')
            edges[step['id'], choice] = None if dest == 'end' else dest
    return edges


def _view(revision, row):
    value = None
    if row:
        value = {**{k: row.data[k] for k in ('business', 'status', 'current_step_id', 'note',
                                               'condition_met', 'history', 'updated_at')},
                 'id': row.id, 'version': row.version, 'candidate_key': row.candidate_key}
    return {'revision': revision, 'trial': value}


def _write(db, actor, key, command):
    revision, name, flow, material, raw, binding, row = _scope(db, actor, key, command.revision)
    steps = flow['steps']
    edges = _edges(steps)
    stamp = now().isoformat()
    request_id = str(command.request_id)
    request_hash = digest(command.model_dump(mode='json'))
    if row and request_id in row.data['requests']:
        _need(row.data['requests'][request_id] == request_hash, '此请求已有其他内容，请重新读取试办记录。')
        # Return the current state even for a replay of an older request.
        return _view(revision, row)
    if command.action == 'start':
        _need(command.version == 0 and not command.trial_id and not command.step_id and not command.note
              and command.condition_met is None, '请从首个步骤开始试办。', 422)
        if row:
            return _view(revision, row)
        _verify_reading(flow, material, raw)
        row = CandidateTrial(id=uid(), workspace_id=actor.workspace_id, actor_id=actor.user_id,
                             candidate_key=key, basis_hash=binding, version=1)
        payload = {'business': name, 'status': 'active', 'current_step_id': steps[0]['id'],
                   'note': '', 'condition_met': None, 'history': [], 'requests': {}}
        db.add(row)
    else:
        _need(row and str(command.trial_id) == row.id and command.version == row.version
              and row.data['status'] == 'active' and command.step_id == row.data['current_step_id'], MOVED)
        step = next((s for s in steps if s['id'] == command.step_id), None)
        _need(step is not None)
        branch = bool(step.get('condition', '').strip())
        _need(branch or command.condition_met is None, '此步骤无需选择条件。', 422)
        payload = {**row.data, 'note': command.note, 'condition_met': command.condition_met}
        if command.action == 'advance':
            _need(command.note.strip(), '请填写本步试办结果。', 422)
            _need(not branch or command.condition_met is not None, '请选择是否满足本步条件。', 422)
            dest = edges[command.step_id, command.condition_met]
            _need(dest is None or all(h['step_id'] != dest for h in payload['history']),
                  '试办流程返回已办理步骤，请先调整流程。')
            history = {'step_id': step['id'], 'name': step['name'], 'note': command.note,
                       'condition_met': command.condition_met, 'at': stamp}
            payload.update(history=[*payload['history'], history], current_step_id=dest,
                           note='', condition_met=None, status='active' if dest else 'completed')
        row.version += 1
    _need(len(payload['requests']) < 2048, '本次试办保存次数已达上限，请联系管理员。')
    row.data = {**payload, 'updated_at': stamp, 'requests': {**payload['requests'], request_id: request_hash}}
    audit(db, actor, 'setup.trial.' + command.action, row.id,
          {'request_id': request_id, 'version': row.version, 'status': payload['status']})
    result = _view(revision, row)
    db.commit()
    return result


def install(router):
    @router.get('/candidates/{candidate_key}/trial')
    def read_trial(candidate_key: str, revision: Annotated[int, Query(ge=1, le=2147483647)],
                   p: P, db: DB, response: Response):
        response.headers['Cache-Control'] = 'no-store'
        current, *_, row = _scope(db, p, candidate_key, revision)
        return _view(current, row)

    @router.post('/candidates/{candidate_key}/trial')
    def write_trial(candidate_key: str, body: TrialCommand, p: P, db: DB, response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return _write(db, p, candidate_key, body)
