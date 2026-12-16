"""End-to-end agent releases using the regular document and workbench APIs."""
from uuid import uuid4

import pytest

from generic_agents.db import engine
from generic_agents.worker import process_once
from tests.test_forest_workflows import CANDIDATES, DRAFT, PARAGRAPHS, _flow
from tests.test_industry_preview import URL, _body
from tests.test_industry_tasks import _command, _create, _post
from tests.test_native_report_reading_pure import doc, p
from tests.test_setup_trial import _ok


def smoke_app(client):
    lines = [*PARAGRAPHS[:5], '包括火情识别与二次核验、火险预判两项功能。',
             '火险预判收集天气、林下植被和巡查计划。',
             '火情识别与二次核验综合视频、传感器等多源线索。达到告警条件时，立即通知值班人员签收。同步安排人员现场核查。',
             '应急处置辅助决策核对道路和物资清单。', *PARAGRAPHS[8:]]
    raw = doc(''.join(p(line) for line in lines) + '<w:p><w:txbxContent/></w:p>')
    uploaded = _ok(client.post('/api/setup/materials', files={'file': ('防火需求.docx', raw)}))
    assert process_once(uploaded['job_id'])
    material = _ok(client.get('/api/setup/materials/' + uploaded['id']))
    pin = {key: material[key] for key in ('id', 'version', 'hash', 'engine')}
    proposal = _ok(client.post(CANDIDATES+'/from-material', json=pin))
    bundle = proposal['bundle']
    items = _ok(client.post(CANDIDATES+'/preview', json=bundle))['candidates']
    smoke = next((item for item in items if item['name']=='火情识别与二次核验'), None)
    assert smoke and len(smoke['steps'])==7, [(b['name'],len(b['steps'])) for b in items]
    revision = _ok(client.get(DRAFT))['revision']
    config = _ok(client.post(CANDIDATES, json={'revision':revision,'bundle':bundle}))
    data = config['configuration']
    data.update(materials=[{**pin,'name':material['name']}], scenarioGroups=proposal['groups'],
                businesses=[b['name'] for b in items], flows={b['name']:_flow(b) for b in items})
    draft = _ok(client.put(DRAFT,json=dict(revision=config['revision'],configuration=data)))
    draft = _ok(client.post(CANDIDATES+'/content-review', json={
        'revision':draft['revision'],'business':smoke['name'],'action':'confirm'}))['draft']
    owner = _ok(client.get('/api/me'))['user_id']
    body = dict(revision=draft['revision'],request_id=str(uuid4()),name='林区核查',domain='林业',keys=[smoke['key']],
                confirm_manual=True,execution='agents',
                bindings={s['role']:owner for s in smoke['steps'] if s['agent']=='人工确认'})
    result = _ok(client.post(URL,json=body))
    assert result['businesses'][0]['sheet']['code']=='smoke'
    return result


def test_generate_smoke(client):
    app = smoke_app(client)
    assert app['execution']=='agents' and len(app['roles'])==3
    assert _ok(client.get(URL+'/'+app['id']+'/automation'))['enabled']


def test_supplement_review_resume_and_case_memory(client):
    from generic_agents.industry_worker import process_app
    app = smoke_app(client)
    ws = _ok(client.get('/api/me'))['workspace_id']
    tick = lambda: process_app(ws,app['id'])
    root = URL+'/'+app['id']
    admin = root+'/automation'
    tasks = root+'/tasks'
    assert not tick()
    for i in range(2):
        body = _create(app['businesses'][0]['key'], subject='北区', title='疑似烟雾',urgent=True)
        row = _ok(client.post(tasks,json=body))
        path = tasks+'/'+row['id']
        read = lambda: _ok(client.get(path))
        for stage in ['intake','dispatch']:
            assert read()['coordination']['stage']==stage
            row = _post(client,path,row,'accept')
            row = _post(client,path,row,'advance',note='已签收并安排核查')
        assert row['automation']['state']=='queued'
        assert client.post(path,json=_command(row,'accept')).status_code==409
        if not i:
            paused = _ok(client.post(admin,json={'enabled':False,'revision':1}))
            assert not tick() and read()['automation']['state']=='paused'
            assert client.post(admin,json={'enabled':True,'revision':1}).status_code==409
            _ok(client.post(admin,json={'enabled':True,'revision':paused['revision']}))
        assert tick()
        assert read()['automation']['state']=='needs_input'
        row = _post(client,path,read(),'accept')
        row = _post(client,path,row,'save',findings={'camera':'alarm'})
        engine().dispose()
        assert read()['findings']=={'camera':'alarm'}
        command = _command(row,'advance')
        row = _ok(client.post(path,json=command))
        assert row['automation']['state']=='queued' and tick()
        row = _ok(client.post(path,json=command))
        assert row['history'][-1]['agent']=='多模感知智能体'
        assert read()['coordination']['stage']=='field' and not tick()
        row = _post(client,path,row,'accept')
        row = _post(client,path,row,'advance',findings={'field':'clear'},note='现场未见异常')
        assert tick() and tick() and not tick()
        row = read()
        assert row['coordination']['stage']=='decide',row.get('automation')
        assert [x['agent'] for x in row['history'][-2:]]==['数据管理智能体','业务智能体']
        assert '待复核' in row['history'][-1]['note']
        if i:
            assert '东坡复查' in row['history'][-1]['note']
        row = _post(client,path,row,'accept')
        evidence = read()['incident_evidence']
        assert evidence['conflict']
        row = _post(client,path,row,'advance',note='东坡复查',evidence_token=evidence['token'])
        assert row['status']=='completed' and len(row['history'])==7
    counts = _ok(client.get(admin))
    assert (counts['learned'],counts['processed'],counts['waiting'],counts['failed'])==(1,6,0,0)


def test_empty_upgrade_is_idempotent_and_old_task_guard(client):
    first = _ok(client.post(URL,json=_body(client)))
    path = URL+'/'+first['id']
    endpoint = path+'/enable-agents'
    body = dict(release_id=first['release_id'])
    app = _ok(client.post(endpoint,json=body))
    assert app['id']==first['id'] and app['release_id']!=first['release_id']
    assert app==_ok(client.post(endpoint,json=body))==_ok(client.get(path))
    assert len(_ok(client.get(URL)))==1
    assert client.post('/api/instances/'+app['id']+'/pause',json={}).status_code!=200


def test_existing_tasks_cannot_change_responsibility(client):
    first = _ok(client.post(URL,json=_body(client)))
    path = URL+'/'+first['id']
    item = _ok(client.post(path+'/tasks',json=_create(first['businesses'][0]['key'])))
    assert client.post(path+'/enable-agents',json={'release_id':first['release_id']}).status_code==409
    assert _ok(client.get(path+'/tasks/'+item['id']))['status']=='pending'


def _alternate_app(client, domain, topic):
    lines = ['3.1 应用场景', '①'+topic, '综合视频、传感器等多源线索。达到告警条件时，立即通知值班人员签收。同步安排人员现场核查。']
    raw = doc(''.join(p(line) for line in lines) + '<w:p><w:txbxContent/></w:p>')
    uploaded = _ok(client.post('/api/setup/materials',files={'file':('业务需求.docx',raw)}))
    assert process_once(uploaded['job_id'])
    doc_view = _ok(client.get('/api/setup/materials/'+uploaded['id']))
    pin = {key:doc_view[key] for key in ('id','version','hash','engine')}
    plan = _ok(client.post(CANDIDATES+'/from-material',json=pin))
    bundle = plan['bundle']
    item, = _ok(client.post(CANDIDATES+'/preview',json=bundle))['candidates']
    draft = _ok(client.post(CANDIDATES,json=dict(revision=_ok(client.get(DRAFT))['revision'],bundle=bundle)))
    config = draft['configuration']
    config.update(materials=[{**pin,'name':doc_view['name']}],scenarioGroups=plan['groups'],
                  businesses=[item['name']],flows={item['name']:_flow(item)})
    draft = _ok(client.put(DRAFT,json=dict(revision=draft['revision'],configuration=config)))
    draft = _ok(client.post(CANDIDATES+'/content-review',json={
        'revision':draft['revision'],'business':item['name'],'action':'confirm'}))['draft']
    owner = _ok(client.get('/api/me'))['user_id']
    return _ok(client.post(URL,json=dict(revision=draft['revision'],request_id=str(uuid4()),name=topic,
           domain=domain,keys=[item['key']],confirm_manual=True,execution='agents',
           bindings={s['role']:owner for s in item['steps'] if s['agent']=='人工确认'})))


@pytest.mark.parametrize('domain,topic', [('土地管理','地块用途变化复核'), ('地质监测','边坡位移异常核查')])
def test_switch_industry_without_a_specialized_sheet(client, domain, topic):
    from generic_agents.industry_worker import process_app
    ws = _ok(client.get('/api/me'))['workspace_id']
    app = _alternate_app(client, domain, topic)
    assert app['domain']==domain and app['businesses'][0]['name']==topic
    assert 'sheet' not in app['businesses'][0]
    tasks = URL+'/'+app['id']+'/tasks'
    row = _ok(client.post(tasks,json=_create(app['businesses'][0]['key'],title=topic,subject='北区')))
    path = tasks+'/'+row['id']
    for _ in range(14):
        row = _ok(client.get(path))
        if row['status']=='completed':
            break
        if row.get('automation',{}).get('state')=='queued':
            assert process_app(ws,app['id'])
            continue
        row = _post(client,path,row,'accept')
        stage = _ok(client.get(path))['coordination']['stage']
        findings = {'sensor':'alarm'} if stage=='observe' else {'field':'alarm'} if stage=='field' else {}
        _post(client,path,row,'advance',note=topic+'已核实',findings=findings)
    assert row['status']=='completed'
    assert [r['agent'] for r in row['history'] if r.get('agent')]==['多模感知智能体','数据管理智能体','业务智能体']
    assert all('烟雾' not in r['note'] and '林区' not in r['note'] for r in row['history'])


def test_second_supplement_keeps_previous_signed_input(client,monkeypatch):
    from generic_agents import industry_execution as run
    from generic_agents.industry_worker import process_app
    app = smoke_app(client)
    ws = _ok(client.get('/api/me'))['workspace_id']
    tick = lambda:process_app(ws,app['id'])
    tasks = URL+'/'+app['id']+'/tasks'
    row = _ok(client.post(tasks,json=_create(app['businesses'][0]['key'])))
    path = tasks+'/'+row['id']
    for _ in range(2):
        row = _post(client,path,row,'accept')
        row = _post(client,path,row,'advance',note='已签收')
    assert tick()
    row = _post(client,path,_ok(client.get(path)),'accept')
    _post(client,path,row,'advance',note='已核对北区',findings={'camera':'clear'})
    with monkeypatch.context() as ctx:
        def additional(*args,**kw):
            raise run.InputNeeded(['遥感影像'])
        ctx.setattr('generic_agents.industry_worker.execute',additional)
        assert tick()
    row = _post(client,path,_ok(client.get(path)),'accept')
    row = _ok(client.get(path))
    assert row['note']=='已核对北区' and row['findings']=={'camera':'clear'}
    _post(client,path,row,'advance',findings={'camera':'clear','satellite':'unknown'})
    assert tick()
    signed = _ok(client.get(path))['history'][-1]
    assert '已核对北区' in signed['note'] and signed['findings']['satellite']=='unknown'


def test_revoke_after_staff_deactivation_then_replace_reviewer(client, account):
    from fastapi.testclient import TestClient
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.api import app
    from generic_agents.industry_automation import IndustryAutomation
    from generic_agents.models import Capability, User
    from tests.test_industry_tasks import _operator
    from tests.test_industry_versions import _configure

    with TestClient(app) as other:
        reviewer, _, foreign = _operator(other, account[2])
        body = _configure(client, reviewer)
        first = _ok(client.post(URL, json=body))
        path = URL+'/'+first['id']+'/automation'
        with Session(engine()) as db, db.begin():
            opt = db.scalar(select(IndustryAutomation).filter_by(app_id=first['id']))
            cap = Capability(workspace_id=account[2], kind='foundation_model', namespace='industry',
                name='retired', release_version='1.0.0', status='disabled', content_hash='a'*64, data={})
            db.add(cap)
            db.flush()
            opt.reasoning_model_id = cap.id
            model_id = cap.id
        stop = dict(enabled=False, revision=_ok(client.get(path))['revision'])
        assert other.post(path, json=stop).status_code == 403
        other.headers['X-Workspace-ID'] = foreign
        assert other.post(path, json=stop).status_code == 404
        with Session(engine()) as db, db.begin():
            db.get(User, reviewer).active = False
        assert client.post(path, json=dict(stop, reasoning_model_id=str(uuid4()))).status_code == 409
        stopped = _ok(client.post(path, json=stop))
        assert not stopped['enabled'] and stopped['reasoning_model_id'] == model_id
        assert client.post(path, json=dict(stop, reasoning_model_id=None)).status_code == 409
        revoke = dict(enabled=False, revision=stopped['revision'], reasoning_model_id=None)
        assert client.post(path, json=dict(revoke, enabled=True)).status_code == 409
        _ok(client.post(path, json=revoke))
        engine().dispose()
        saved = _ok(client.get(path))
        assert not saved['enabled'] and saved['reasoning_model_id'] is None
        assert saved['revision'] == stop['revision']+2
        revised = dict(body, request_id=str(uuid4()), target_id=first['id'], base_release_id=first['release_id'],
                       bindings={**body['bindings'], '审核员':body['bindings']['核查员']})
        assert _ok(client.post(URL, json=revised))['release_number'] == 2
        assert not _ok(client.get(path))['enabled']
