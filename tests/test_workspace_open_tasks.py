"""Integration coverage for the scoped inbox, not a field incident test."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.models import Capability, DomainInstance, InstanceRelease, Task, User, Workspace


def test_open_tasks_outlive_history_cutoff_and_scope_by_business(client, account):
    username, _, workspace_id = account
    with Session(engine()) as db:
        actor = db.scalar(select(User.id).where(User.username == username))
        workspace = Workspace(name='另一工作区')
        domain = DomainInstance(workspace_id=workspace_id, namespace='a', status='active')
        other = DomainInstance(workspace_id=workspace_id, namespace='b')
        cap = Capability(workspace_id=workspace_id, namespace='a', name='test', release_version='1',
                         kind='package', content_hash='a' * 64)
        db.add_all([domain, other, cap, workspace])
        db.flush()
        foreign = DomainInstance(workspace_id=workspace.id, namespace='c')
        snapshot = {'businesses': [{'name': '复核', 'id': 'a', 'flow': {'steps': [
            {'id': 'one', 'name': '确认结果', 'role': '现场员'},
            {'id': 'two', 'name': '组织核查', 'role': '值班员'}]}}],
            'semantic_runtime_plan': {'graph_adoptions': [{'binding': {'business_name': '复核',
                'graph': {'nodes': [{'id': k, 'kind': 'human', 'source_step_id': k} for k in ['one', 'two']]}}}]}}
        release = InstanceRelease(workspace_id=workspace_id, instance_id=domain.id, release_number=1,
                                  actor_id=actor, configuration_hash='d' * 64, data={'snapshot': snapshot})
        db.add_all([release, foreign])
        db.flush()
        domain.active_release_id = release.id
        api = f'/api/workspace/instances/{domain.id}'
        foreign_api = f'/api/workspace/instances/{foreign.id}'
        epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)

        def add(name, age, status='workflow_waiting', business='a', scope=domain, owner=workspace_id, **fields):
            db.add(Task(title=name, status=status, workspace_id=owner, package_id=cap.id, owner_id=actor,
                        created_at=epoch + timedelta(minutes=age), data={
                            'instance_id': scope.id, 'instance_release_id': release.id,
                            'business_id': business, 'business_name': '复核',
                            'workflow_runtime': {'current_step_id': 'one', 'drafts': {'x': 'private'}}, **fields}))

        def signal(level):
            return {'basis': {'extracted': {'anomalies': [{'severity': level}]}}}

        add('较早的紧急线索', 0, perception_signal=signal('critical'))
        add('标题写紧急也不提级', -3, goal_spec={'deadline': '2026-19-99T12:00:00Z'})
        add('等待两人', -2, business='a', workflow_runtime={'current_step_id': None},
            graph_runtime={'activations': {k: {'node_id': k, 'status': 'ready'} for k in ['one', 'two']}},
            goal_spec={'deadline': '2026-01-01T09:30:00+08:00'})
        add('其他场景', -1, business='b', perception_signal=signal('high'))
        add('其他实例', -10, scope=other, perception_signal=signal('critical'))
        add('其他工作区', -11, owner=workspace.id, perception_signal=signal('critical'))
        for i, status in enumerate(['workflow_completed', 'workflow_cancelled', 'workflow_stopped', 'approval_accepted']):
            add('结束', i, status=status, perception_signal=signal('critical'))
        for i in range(201):
            add('已办结', i + 1, status='workflow_completed')
        db.commit()

    assert len(client.get(api + '/tasks').json()) == 200
    inbox = api + '/open-tasks'
    result = client.get(inbox, params={'limit': 2})
    assert result.status_code == 200, result.text[:300]
    first = result.json()
    assert first['has_more'] is True
    assert [item['title'] for item in first['items']] == ['较早的紧急线索', '其他场景']
    assert [item['signal_rank'] for item in first['items']] == [3, 2]
    assert first['items'][0]['stages'] == [{'name': '确认结果', 'role': '现场员'}]
    assert 'drafts' not in result.text and 'perception_signal' not in result.text
    rest = client.get(inbox, params={'offset': 2}).json()
    assert rest['has_more'] is False
    assert {item['title'] for item in rest['items']} == {'等待两人', '标题写紧急也不提级'}
    assert next(item for item in rest['items'] if item['title'].startswith('标题'))['deadline'] is None
    if engine().dialect.server_version_info >= (16,):
        assert rest['items'][0]['title'] == '等待两人'
    assert next(item for item in rest['items'] if item['title'] == '等待两人')['stages'] == [
        {'name': '确认结果', 'role': '现场员'}, {'name': '组织核查', 'role': '值班员'}]
    assert client.get(inbox, params={'business_id': 'b', 'limit': 1}).json()['items'][0]['title'] == '其他场景'
    assert client.get(inbox, params={'business_id': 'c'}).json()['items'] == []
    assert client.get(inbox, params={'offset': -1}).status_code == 422
    assert client.get(inbox, params={'limit': 51}).status_code == 422
    assert client.get(foreign_api + '/open-tasks').status_code == 404
