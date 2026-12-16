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
    with Session(engine()) as db:
        row = db.get(InstanceRelease,second['release_id'])
        row.data = {**row.data,'snapshot':{**row.data['snapshot'],'name':'篡改的旧版'}}
        db.commit()
    assert client.post(base+'/restore',json=_rollback(third,second)).status_code==409
    assert _ok(client.get(base))==third


def test_first_collaborative_version_can_be_number_two(client):
    from tests.test_industry_preview import _body
    from tests.test_industry_task_versions import _update

    legacy = _ok(client.post(URL, json=_body(client)))
    base = URL+'/'+legacy['id']
    initial = _ok(client.post(base+'/enable-agents',json=dict(release_id=legacy['release_id'])))
    assert initial['release_number']==2
    next_version = _ok(_update(client,initial))
    assert next_version['release_number']==3
    # A pre-upgrade manual draft has never been a runnable agent version.
    assert client.post(base+'/restore',json=_rollback(next_version,legacy)).status_code==409
    restored = _ok(client.post(base+'/restore',json=_rollback(next_version,initial)))
    assert restored['release_number']==4 and restored['name']==initial['name']
    assert [r['release_number'] for r in _ok(client.get(base+'/versions'))]==[4,3,2]
