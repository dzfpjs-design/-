"""Private, immutable field photos. No cloud grant or workspace-wide evidence record."""
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from sqlalchemy import select

from .evidence import inspect_content
from .industry_preview import load_task_app
from .industry_photo_models import IndustryPhoto
from .services import audit, scoped
from .setup_api import DB, P

router = APIRouter(prefix='/api/industry-apps/{app_id}/tasks/{task_id}/photos')
MAX_BYTES = 5 * 1024 * 1024
MAX_UNATTACHED = 16


def _task(db, p, app_id, task_id, *, write):
    from .industry_task_models import IndustryTask
    app = load_task_app(db, p, app_id, task_id, for_write=write, task_only=True)
    row = scoped(db, IndustryTask, task_id, p, write)
    if row.app_id != app_id or row.release_id != app['release_id']:
        raise HTTPException(404, '未找到这项任务。')
    from .industry_objects import guard
    guard(app, p, row.business_key)
    return row


def _own(p, app_id, task_id, step_id):
    return (IndustryPhoto.workspace_id == p.workspace_id, IndustryPhoto.actor_id == p.user_id,
            IndustryPhoto.app_id == app_id, IndustryPhoto.task_id == task_id, IndustryPhoto.step_id == step_id)


def _verify(photo):
    if not photo.content or sha256(photo.content).hexdigest() != photo.sha256:
        raise HTTPException(409, '照片暂时无法核对，请重新上传。')


def validate_attachments(db, p, app_id, task, step_id, attachment_ids):
    if not attachment_ids:
        return
    ids = {str(i) for i in attachment_ids}
    photos = db.scalars(select(IndustryPhoto).where(
        IndustryPhoto.workspace_id == p.workspace_id, IndustryPhoto.app_id == app_id,
        IndustryPhoto.task_id == task.id, IndustryPhoto.step_id == step_id,
        IndustryPhoto.id.in_(ids),
        # Only attachments already pinned to this exact saved draft follow a handover.
        (IndustryPhoto.actor_id == p.user_id) | IndustryPhoto.id.in_(task.attachment_ids))).all()
    if len(ids) != len(attachment_ids) or len(ids) > 4 or len(photos) != len(ids):
        raise HTTPException(422, '请使用自己在当前步骤上传的照片，最多四张。')
    for photo in photos:
        _verify(photo)


def _make_room(db, p, task, scope):
    """Bound temporary uploads, never signed evidence. The task row is locked."""
    from .industry_automation import IndustryWork

    photos = db.scalars(select(IndustryPhoto).where(*scope).order_by(
        IndustryPhoto.created_at, IndustryPhoto.id)).all()
    if len(photos) < MAX_UNATTACHED:
        return
    protected = set(task.attachment_ids)
    for item in task.history:
        protected.update(item.get('attachment_ids', []))
    # A supplement may be returned for additional facts before the agent
    # completes the step. These signed submissions are not in task.history yet.
    supplied = db.scalar(select(IndustryWork.supplied).filter_by(
        workspace_id=p.workspace_id, app_id=task.app_id, task_id=task.id,
        release_id=task.release_id, step_id=task.current_step_id))
    if supplied:
        for item in [supplied, *supplied.get('previous', [])]:
            protected.update(item.get('attachment_ids', []))
    pending = [photo for photo in photos if photo.id not in protected]
    # Reserve one slot for the incoming photo in the same transaction.
    for photo in pending[:max(0, len(pending) + 1 - MAX_UNATTACHED)]:
        audit(db, p, 'industry.photo.expired', photo.id, {'task_id': task.id, 'step_id': photo.step_id})
        db.delete(photo)


@router.post('')
def add_photo(app_id: str, task_id: str, step_id: str, version: int,
              file: Annotated[UploadFile, File()], db: DB, p: P):
    content = file.file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(413, '每张照片最多 5 MB。')
    if file.content_type not in ('image/jpeg', 'image/png'):
        raise HTTPException(415, '请选择 JPG 或 PNG 格式的照片。')
    inspect_content(content, file.content_type)
    task = _task(db, p, app_id, task_id, write=True)
    if (task.status != 'in_progress' or task.current_step_id != step_id or
            task.accepted_by != p.user_id or task.version != version):
        raise HTTPException(409, '当前步骤或办理人已变化，请刷新任务。')
    scope = _own(p, app_id, task_id, step_id)
    fingerprint = sha256(content).hexdigest()
    previous = db.scalar(select(IndustryPhoto).where(*scope, IndustryPhoto.sha256 == fingerprint))
    if previous:
        _verify(previous)
        return {'id': previous.id}
    _make_room(db, p, task, scope)
    photo = IndustryPhoto(workspace_id=p.workspace_id, actor_id=p.user_id, app_id=app_id,
                          task_id=task_id, step_id=step_id, content=content, sha256=fingerprint,
                          media_type=file.content_type)
    db.add(photo)
    db.flush()
    audit(db, p, 'industry.photo.uploaded', photo.id, {'task_id': task_id, 'step_id': step_id})
    db.commit()
    return {'id': photo.id}


@router.get('/{photo_id}')
def read_photo(app_id: str, task_id: str, photo_id: UUID, db: DB, p: P):
    task = _task(db, p, app_id, task_id, write=False)
    photo = scoped(db, IndustryPhoto, str(photo_id), p)
    draft_owner = (task.status == 'in_progress' and task.current_step_id == photo.step_id
                   and task.accepted_by == p.user_id
                   and (photo.actor_id == p.user_id or photo.id in task.attachment_ids))
    submitted = any(item['step_id'] == photo.step_id and photo.id in item['attachment_ids']
                    for item in task.history)
    if photo.task_id != task_id or photo.app_id != app_id or not (draft_owner or submitted):
        raise HTTPException(404, '当前无法查看这张照片。')
    _verify(photo)
    return Response(photo.content, media_type=photo.media_type,
                    headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                             'Content-Disposition': 'inline; filename="field-photo"'})
