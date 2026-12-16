"""A confirmed flow must survive publication, revision, retried delivery and rollback."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.api import app
from generic_agents.db import engine
from generic_agents.models import DomainInstance, InstanceRelease
from tests.test_industry_preview import URL
from tests.test_industry_tasks import _command, _create, _operator, _photo, _post
from tests.test_setup_trial import _fixture, _ok

DRAFT = '/api/setup/draft'
NAME = '林地变化核查'


def _approved(client, *, revised=False):
    if not revised:
        _fixture(client, confirm=False)
    draft = _ok(client.get(DRAFT))
    data = draft['configuration']
    old = data['businesses'][0]
    flow = data['flows'].pop(old)
    data['businesses'] = [NAME]
    data['flows'][NAME] = flow
    steps = flow['steps']
    for step, label, role in zip(steps, ['比对批文', '现场核查', '复核归档'], ['核查员','核查员','审核员']):
        step.update(name=label, role=role, agent='人工确认', purpose=label,
                    output='办理意见', nextId='auto', elseId='end', condition='')
    if revised:
        steps[0].update(condition='变化范围超出批准界线', elseId='s2')
        steps[1].update(photoRequired=True, name='越界现场取证')
        steps[2].update(independentReview=True)
    saved = _ok(client.put(DRAFT, json=dict(configuration=data, revision=draft['revision'])))
    signed = _ok(client.post('/api/setup/candidates/content-review', json=dict(
        revision=saved['revision'], business=NAME, action='confirm')))['draft']
    return signed['revision'], flow['candidateKey']


def _configure(client, reviewer):
    revision, key = _approved(client)
    owner = _ok(client.get('/api/me'))['user_id']
    return dict(revision=revision, request_id=str(uuid4()), name='林业管护', domain='林业',
                keys=[key], bindings={'核查员':owner, '审核员':reviewer}, confirm_manual=True, execution='agents')


def _revise(client, body, old):
    rev, _ = _approved(client, revised=True)
    return dict(body, revision=rev, request_id=str(uuid4()), target_id=old['id'], base_release_id=old['release_id'])


def _rollback(current, original):
    return dict(base_release_id=current['release_id'], source_release_id=original['release_id'],
                request_id=str(uuid4()))


def test_branch_review_and_photo_survive_restore(client, account):
    with TestClient(app) as field:
        reviewer, _, other = _operator(field, account[2])
        body = _configure(client, reviewer)
        first = _ok(client.post(URL, json=body))
        base = URL+'/'+first['id']
        tasks = base+'/tasks'
        start = _create(body['keys'][0], title='北坡图斑复查', subject='北坡', release_id=first['release_id'])
        old = _ok(client.post(tasks, json=start))
        old_path = tasks+'/'+old['id']
        old = _post(client, old_path, old, 'accept')
        old = _post(client, old_path, old, 'save', note='一版待办')
        updated = _revise(client, body, first)
        assert client.post(URL, json={**updated, 'bindings': dict.fromkeys(body['bindings'], body['bindings']['核查员'])}).status_code == 422
        second = _ok(client.post(URL, json=updated))
        assert second['id']==first['id'] and second['release_number']==2
        assert _ok(client.post(URL,json=updated))==second
        assert client.post(URL,json={**updated,'request_id':str(uuid4())}).status_code==409
        assert _ok(client.post(tasks,json=start))['id']==old['id']
        assert client.post(tasks,json={**start,'request_id':str(uuid4())}).status_code==409
        assert field.get(base+'/versions').status_code==403
        assert field.get(base,headers={'X-Workspace-ID':other}).status_code==404
        fresh = _ok(client.post(tasks, json={**start,'release_id':second['release_id'],'request_id':str(uuid4())}))
        path = tasks+'/'+fresh['id']
        fresh = _post(client, path, fresh, 'accept')
        fresh = _post(client, path, fresh, 'advance', note='核实边界', condition_met=True)
        assert fresh['current_step_name']=='越界现场取证'
        fresh = _post(client, path, fresh, 'accept')
        assert client.post(path,json=_command(fresh,'advance',note='无照片')).status_code==422
        photo = _ok(_photo(client, path, fresh))['id']
        fresh = _post(client,path,fresh,'save',attachment_ids=[photo],note='已拍照')
        restore = _rollback(second, first)
        third = _ok(client.post(base+'/restore',json=restore))
        assert third['release_number']==3 and third['businesses']==first['businesses']
        assert _ok(client.post(base+'/restore',json=restore))==third
        engine().dispose()
        assert len(_ok(client.get(URL)))==1 and _ok(client.get(base))==third
        assert _ok(client.get(old_path))['note']=='一版待办'
        assert _ok(client.get(path))['attachment_ids']==[photo]
        assert _ok(client.get(path))['task_app']['release_number']==2
        assert _ok(client.post(URL,json=updated))['release_id']==second['release_id']
        old = _post(client,old_path,old,'advance')
        assert old['current_step_name']=='现场核查'
        old = _post(client,old_path,old,'accept')
        old = _post(client,old_path,old,'advance',note='原流程无需照片')
        fresh = _post(client,path,fresh,'advance')
        assert client.post(path,json=_command(fresh,'accept')).status_code==403
        for url,row in [(path,fresh),(old_path,old)]:
            row = _post(field,url,row,'accept')
            assert _post(field,url,row,'advance',note='已复核')['status']=='completed'
        assert field.get(path+'/photos/'+photo).status_code==200
        rows = _ok(client.get(base+'/versions'))
        assert [r['release_number'] for r in rows]==[3,2,1]
        assert rows[0]['restored_from']==1 and rows[0]['active']
        assert not rows[-1]['restorable'] and rows[-1]['reason']=='与当前配置相同'
        changes = ' '.join(rows[1]['changes'])
        assert rows[1]['restorable'] and all(label in changes for label in
            ['变化范围超出批准界线', '否则转到复核归档', '须上传照片', '独立审核'])
        assert 'user_id' not in changes and 's2' not in changes
        assert rows[0]['context']['prior_days'] == 365
        assert all(r['pending_count']==0 for r in rows)
        current = _ok(client.post(tasks,json={**start,'request_id':str(uuid4()),'release_id':third['release_id']}))
        assert current['release_number']==3
        with Session(engine()) as db:
            assert db.get(DomainInstance, first['id']).active_release_id==third['release_id']
            assert len(db.scalars(select(InstanceRelease).where(InstanceRelease.instance_id==first['id'])).all())==3


def test_update_contention_same_name_and_foreign_restore(client, account):
    with TestClient(app) as field:
        body = _configure(client, _operator(field, account[2])[0])
        first = _ok(client.post(URL,json=body))
        other = _ok(client.post(URL,json={**body,'request_id':str(uuid4()),'domain':'林政'}))
        assert first['id']!=other['id']
        updated = _revise(client,body,first)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _:client.post(URL,json=updated), range(2)))
        second = _ok(responses[0])
        assert second==_ok(responses[1])
        base = URL+'/'+first['id']
        assert client.post(base+'/restore', json=_rollback(second,other)).status_code==409
        assert _ok(client.get(base))==second
        assert len(_ok(client.get(base+'/versions')))==2
        assert _ok(client.get(URL+'/'+other['id']))==other



def test_no_restore_of_revoked_grants_or_tampered_history(client):
    from tests.test_industry_automation import smoke_app
    from tests.test_industry_observation import _sources
    from tests.test_industry_task_versions import _update

    first = smoke_app(client)
    base = URL+'/'+first['id']
    _, path, binding, _ = _sources(client, first)
    _ok(client.put(path,json=binding))
    second = _ok(_update(client,first))
    live, = _ok(client.get(path))['grants']
    _ok(client.put(path,json={**binding, 'bound':False,'version':live['version']}))
    config = _ok(client.get(base+'/automation'))
    _ok(client.post(base+'/automation',json={'enabled':False,'revision':config['revision']}))
    third = _ok(client.post(base+'/restore',json=_rollback(second,first)))
    assert not _ok(client.get(path))['grants'][0]['bound']
    assert not _ok(client.get(base+'/automation'))['enabled']
    rows = _ok(client.get(base+'/versions'))
    assert [r['context']['observations'] for r in rows]==[0,1,0]
    assert [r['context']['automation'] for r in rows]==[False,True,True]
    assert all('capabilities' not in r['context'] for r in rows)
    with Session(engine()) as db:
        row = db.get(InstanceRelease,second['release_id'])
        pins = row.data['snapshot']['publication']['context']
        assert len(pins['capabilities'])==2
        assert pins['observations'][0]['source']==binding['source_id']
        assert pins['observations'][0]['threshold']==binding['threshold']
        assert 'credentials' not in str(pins) and 'endpoint' not in str(pins)
        row.data = {**row.data,'snapshot':{**row.data['snapshot'],'name':'篡改的旧版'}}
        db.commit()
    assert client.post(base+'/restore',json=_rollback(third,second)).status_code==409
    assert _ok(client.get(base))==third


def test_first_collaborative_version_can_be_number_two(client):
    from tests.test_industry_preview import _body
    from tests.test_industry_task_versions import _update

    manual = _body(client)
    legacy = _ok(client.post(URL, json=manual))
    base = URL+'/'+legacy['id']
    initial = _ok(client.post(base+'/enable-agents',json=dict(release_id=legacy['release_id'])))
    assert initial['release_number']==2
    repeated = _ok(client.post(URL, json={**manual, 'execution':'agents', 'request_id':str(uuid4()),
        'bindings':{key: person['user_id'] for key, person in initial['roles'].items()}}))
    assert repeated == initial
    assert len(_ok(client.get(URL))) == 1
    next_version = _ok(_update(client,initial))
    assert next_version['release_number']==3
    # A pre-upgrade manual draft has never been a runnable agent version.
    assert client.post(base+'/restore',json=_rollback(next_version,legacy)).status_code==409
    restored = _ok(client.post(base+'/restore',json=_rollback(next_version,initial)))
    assert restored['release_number']==4 and restored['name']==initial['name']
    assert [r['release_number'] for r in _ok(client.get(base+'/versions'))]==[4,3,2]


def test_receipt_after_restart_scoped_to_publisher_and_workspace(client, account):
    from generic_agents.models import Membership
    with TestClient(app) as other:
        actor, _, foreign = _operator(other, account[2])
        body = _configure(client, actor)
        path = URL + '/receipts/' + body['request_id']
        assert _ok(client.get(path)) == {'saved': False}
        first = _ok(client.post(URL, json=body))
        engine().dispose()
        reply = client.get(path)
        assert 'no-store' in reply.headers['cache-control']
        assert _ok(reply) == dict(saved=True, name=first['name'], id=first['id'], release_number=1, current=True)
        assert other.get(path).status_code == 403
        other.headers['X-Workspace-ID'] = foreign
        assert _ok(other.get(path)) == {'saved': False}
        updated = _revise(client, body, first)
        _ok(client.post(URL, json=updated))
        assert _ok(client.get(path))['current'] is False
        with Session(engine()) as db, db.begin():
            db.scalar(select(Membership).filter_by(workspace_id=account[2], user_id=actor)).role = 'admin'
        other.headers['X-Workspace-ID'] = account[2]
        assert _ok(other.get(path)) == {'saved': False}


def test_independent_review_return_keeps_original_and_supplement_after_restore(client, account):
    from io import BytesIO
    from PIL import Image
    from tests.test_file_perception import png

    with TestClient(app) as reviewer:
        actor, username, _ = _operator(reviewer, account[2])
        body = _configure(client, actor)
        first = _ok(client.post(URL, json=body))
        second = _ok(client.post(URL, json=_revise(client, body, first)))
        base = URL + '/' + first['id']
        tasks = base + '/tasks'
        start = _create(body['keys'][0], title='西坡越界核查', subject='西坡',
                        description='比对变化范围与批文界线', release_id=second['release_id'])
        row = _ok(client.post(tasks, json=start))
        path = tasks + '/' + row['id']
        row = _post(client, path, row, 'accept')
        row = _post(client, path, row, 'advance', note='界线外有变化', condition_met=True)
        row = _post(client, path, row, 'accept')
        field_step = row['current_step_id']
        original = _ok(_photo(client, path, row))['id']
        row = _post(client, path, row, 'advance', note='已拍摄西坡现状', attachment_ids=[original])
        review_step = row['current_step_id']
        reason = '照片缺少西侧界桩，请补拍界桩与现场的相对位置'

        assert 'return_to' not in _ok(reviewer.get(path))
        assert reviewer.post(path, json=_command(row, 'return', note=reason)).status_code == 409
        row = _post(reviewer, path, row, 'accept')
        assert _ok(reviewer.get(path))['return_to'] == {'name': '越界现场取证', 'role': '核查员'}
        assert 'return_to' not in _ok(client.get(path))
        assert client.post(path, json=_command(row, 'return', note=reason)).status_code == 403
        assert reviewer.post(path, json=_command(row, 'return', note='   ')).status_code == 422
        request = _command(row, 'return', note=reason)
        returned = _ok(reviewer.post(path, json=request))
        assert returned['status'] == 'pending' and returned['current_step_id'] == field_step
        assert returned['accepted_at'] is None and returned['version'] == row['version'] + 1
        assert _ok(reviewer.post(path, json=request)) == returned
        assert reviewer.post(path, json={**request, 'note': '另一个原因'}).status_code == 409
        assert len(returned['history']) == 3
        record = returned['history'][-1]
        assert record['step_id'] == review_step and record['returned_to'] == field_step
        assert record['note'] == reason and record['username'] == username
        assert record['accepted_at'] == row['accepted_at'] and 'user_id' not in record

        third = _ok(client.post(base + '/restore', json=_rollback(second, first)))
        assert third['release_number'] == 3
        engine().dispose()
        row = _ok(client.get(path))
        assert row['task_app']['release_id'] == second['release_id']
        assert row['history'] == returned['history']
        assert reviewer.post(path, json=_command(row, 'accept')).status_code == 403
        assert client.post(path, json=_command(row, 'advance', note='未签收')).status_code == 409
        row = _post(client, path, row, 'accept')
        assert not row['attachment_ids'] and not row['note']
        assert client.post(path, json=_command(row, 'advance', note='没有补拍')).status_code == 422

        # 同一办理人、同一步骤的相同照片会去重，补拍必须使用不同的图片验证。
        image = BytesIO()
        Image.new('RGB', (100, 60), 'green').save(image, 'PNG')
        extra = _ok(client.post(path + '/photos', params={'step_id': field_step, 'version': row['version']},
                                files={'file': ('marker.png', image.getvalue(), 'image/png')}))['id']
        assert extra != original
        row = _post(client, path, row, 'save', note='已补拍西侧界桩', attachment_ids=[extra])
        row = _ok(client.get(path))
        assert row['attachment_ids'] == [extra] and row['history'][-1] == record
        row = _post(client, path, row, 'advance')
        assert row['status'] == 'pending' and row['current_step_id'] == review_step
        assert client.post(path, json=_command(row, 'accept')).status_code == 403
        row = _post(reviewer, path, row, 'accept')
        assert row['note'] == '' and row['attachment_ids'] == []
        closed = _post(reviewer, path, row, 'advance', note='照片与界线相符，予以归档')
        engine().dispose()
        final = _ok(client.get(path))
        assert final['status'] == 'completed' and final['release_number'] == 2
        assert _ok(reviewer.post(path, json=request))['version'] == closed['version'] == final['version']
        assert final['history'][:3] == returned['history']
        assert [entry['note'] for entry in final['history']] == [
            '界线外有变化', '已拍摄西坡现状', reason, '已补拍西侧界桩', '照片与界线相符，予以归档']
        assert [entry['attachment_ids'] for entry in final['history']] == [[], [original], [], [extra], []]
        for photo, content in [(original, png()), (extra, image.getvalue())]:
            response = reviewer.get(path + '/photos/' + photo)
            assert response.status_code == 200 and response.content == content
