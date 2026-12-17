"""A published job retains its evidence across source annotations and repeated returns."""
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.industry_photo_models import IndustryPhoto
from generic_agents.industry_worker import process_app
from generic_agents.models import SetupMaterial
from tests.test_industry_automation import smoke_app
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _operator, _post
from tests.test_industry_versions import DRAFT, _configure, _revise, _rollback
from tests.test_setup_trial import _ok


def _annotate(client):
    draft = _ok(client.get(DRAFT))
    data = draft['configuration']
    data['materials'][0]['note'] = '档案柜第二层，交接给下一班'
    return _ok(client.put(DRAFT, json=dict(revision=draft['revision'], configuration=data)))


def _task(client, release):
    jobs = URL + '/' + release['id'] + '/tasks'
    row = _ok(client.post(jobs, json=_create(release['businesses'][0]['key'],
                                             release_id=release['release_id'])))
    return jobs + '/' + row['id'], _post(client, jobs + '/' + row['id'], row, 'accept')


def test_note_does_not_revoke_issued_jobs_or_restore_but_new_publication_needs_review(client, account):
    with TestClient(app) as other:
        reviewer, _, _ = _operator(other, account[2])
        body = _configure(client, reviewer)
        first = _ok(client.post(URL, json=body))
        path, row = _task(client, first)
        second = _ok(client.post(URL, json=_revise(client, body, first)))
        draft = _annotate(client)
        assert draft['configuration']['materials'][0]['version'] > first['source']['version']
        current = dict(body, revision=draft['revision'], request_id=str(uuid4()))
        assert client.post(URL, json=current).status_code == 409
        row = _post(client, path, row, 'save', note='备注已更新，界线不变')
        engine().dispose()
        restored = _ok(client.post(URL + '/' + first['id'] + '/restore', json=_rollback(second, first)))
        assert restored['source'] == first['source']
        result = _post(client, path, row, 'advance')
        assert result['release_id'] == first['release_id']
        assert result['history'][0]['note'] == row['note']


def test_metadata_does_not_disable_worker_but_content_and_custody_stay_pinned(client, account):
    release = smoke_app(client)
    path, row = _task(client, release)
    row = _post(client, path, row, 'advance', note='签收')
    row = _post(client, path, row, 'accept')
    row = _post(client, path, row, 'advance', note='已安排核查')
    assert row['automation']['state'] == 'queued'
    _annotate(client)
    assert process_app(account[2], release['id'])
    row = _ok(client.get(path))
    assert row['automation']['state'] == 'needs_input'
    row = _post(client, path, row, 'accept')
    pin = release['source']
    replacement = _ok(client.post('/api/setup/materials',
                                  files={'file': ('新材料.txt', '不同的资料'.encode())}))
    with Session(engine()) as db:
        material = db.get(SetupMaterial, pin['id'])
        other = db.get(SetupMaterial, replacement['id'])
        changes = dict(archived=True, evidence_id=other.evidence_id, sha256=sha256(b'altered source').hexdigest(),
                       data={**material.data, 'blocks': []}, version=pin['version'] - 1)
        for field, changed in changes.items():
            original = getattr(material, field)
            setattr(material, field, changed)
            db.commit()
            assert client.post(path, json=_command(row, 'save', note='核查')).status_code == 409, field
            setattr(material, field, original)
            db.commit()
    original_path = settings().storage_dir / account[2] / (pin['hash'] + '.bin')
    original_bytes = original_path.read_bytes()
    try:
        original_path.write_bytes(b'changed content')
        assert client.post(path, json=_command(row, 'save', note='核查')).status_code == 409
    finally:
        original_path.write_bytes(original_bytes)
    _post(client, path, row, 'save', note='已核对')


def _upload(client, path, row, color):
    image = BytesIO()
    Image.new('RGB', (80, 60), (color, 10, 20)).save(image, 'PNG')
    result = client.post(path + '/photos', params={'step_id': row['current_step_id'], 'version': row['version']},
                         files={'file': ('林班照片.png', image.getvalue(), 'image/png')})
    return _ok(result)['id']


def test_four_returns_and_replacements_preserve_submitted_and_saved_photos(client, account):
    with TestClient(app) as other:
        reviewer, _, _ = _operator(other, account[2])
        body = _configure(client, reviewer)
        first = _ok(client.post(URL, json=body))
        release = _ok(client.post(URL, json=_revise(client, body, first)))
        path, row = _task(client, release)
        row = _post(client, path, row, 'advance', note='界线外有变化', condition_met=True)
        signed = []
        for attempt in range(4):
            row = _post(client, path, row, 'accept')
            photos = [_upload(client, path, row, 4 * attempt + i) for i in range(4)]
            signed.extend(photos)
            row = _post(client, path, row, 'advance', note='已拍照', attachment_ids=photos)
            row = _post(other, path, row, 'accept')
            row = _post(other, path, row, 'return', note='请补充其他角度')
        row = _post(client, path, row, 'accept')
        kept = _upload(client, path, row, 16)
        row = _post(client, path, row, 'save', note='再核查', attachment_ids=[kept])
        scratch = [_upload(client, path, row, color) for color in range(17, 36)]
        assert _upload(client, path, row, 16) == kept
        engine().dispose()
        assert _ok(client.get(path))['attachment_ids'] == [kept]
        assert client.get(path + '/photos/' + scratch[0]).status_code == 404
        assert other.get(path + '/photos/' + kept).status_code == 404
        with Session(engine()) as db:
            photos = set(db.scalars(select(IndustryPhoto.id).filter_by(task_id=row['id'])))
            assert photos == set(signed + [kept] + scratch[-16:])
        row = _post(client, path, row, 'advance')
        row = _post(other, path, row, 'accept')
        assert _post(other, path, row, 'advance', note='归档')['status'] == 'completed'
        for photo_id in signed + [kept]:
            assert other.get(path + '/photos/' + photo_id).status_code == 200
        assert client.get(path + '/photos/' + scratch[-1]).status_code == 404


def test_evidence_in_prior_supplement_survives_temporary_photo_replacement(client, account):
    from tests.test_forest_agent_journeys import _complete, _publish
    from tests.test_industry_object_recovery import _new_plan, _opinion

    with TestClient(app) as field:
        actor, _, _ = _operator(field, account[2])
        release = _publish(client, actor)
        source = _complete(client, field, release, 'storm', '南坡')
        tasks = URL + '/' + release['id'] + '/tasks'
        case = _ok(client.post(tasks, json=_new_plan(release, source)))
        path = tasks + '/' + case['id']
        review = tasks + '/' + source['id'] + '/object-review'
        supplied = []
        for revision in (1, 2):
            assert process_app(account[2], release['id'])
            opened = _ok(client.get(path))
            assert opened['automation']['state'] == 'needs_input'
            row = _post(client, path, opened, 'accept')
            supplied.append(_upload(client, path, row, revision))
            fields = {'stand': '低坡混交林', 'goal': '促进天然更新', **opened['object_record']['suggested']}
            _post(client, path, row, 'advance', answers=fields, attachment_ids=[supplied[-1]],
                  origin_token=opened['object_record']['origin_token'], note='现场补查')
            _ok(client.post(review, json=_opinion(revision, '修复范围已更新')))
        assert process_app(account[2], release['id'])
        row = _post(client, path, _ok(client.get(path)), 'accept')
        assert not row['history'] and row['attachment_ids'] == supplied[-1:]
        row = _post(client, path, row, 'save', attachment_ids=[])
        for color in range(3, 22):
            _upload(client, path, row, color)
        engine().dispose()
        for photo_id in supplied:
            assert client.get(path + '/photos/' + photo_id).status_code == 200
            assert field.get(path + '/photos/' + photo_id).status_code == 404
