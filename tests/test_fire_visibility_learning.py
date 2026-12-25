"""Synthetic review records only. No service, database, images or learned weights."""
from datetime import datetime, timezone
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from generic_agents import fire_learning, fire_review as review
from generic_agents.contracts import digest


@pytest.fixture
def camera():
    watch = Obj(id='watch', workspace_id='ws', channel_id='camera', actor_id='operator', grant_id='grant',
                data=dict(endpoint='source', models=['primary', 'secondary'], proof='proof', grant=1, automation=1))
    grant = Obj(id='grant', entity_id='entity', source_id='source', extractor_id='extractor',
                app_id='app', release_id='release', enabled_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                data=dict(threshold=.8, metric='smoke_probability', source='camera', max_age_seconds=30, subject='area'))
    return watch, grant


def test_boost_preserves_alarms_and_manual_review_and_skips_limited_pictures(camera, monkeypatch):
    active = dict(partition=review.partition.POLICY, revision=1, model={})
    monkeypatch.setattr(review, '_book', lambda *_: Obj(data=dict(active=active)))
    monkeypatch.setattr(review, '_allowed', lambda *_: True)
    verify = Mock(return_value=True)
    monkeypatch.setattr(review, '_training_intact', verify)
    predict = Mock(return_value=dict(follow_up=True))
    monkeypatch.setattr(fire_learning, 'predict', predict)
    blocked = [dict(secondary_score=.4, **flags) for flags in (
        dict(visibility='limited'), dict(visibility='unknown'), dict(lower_detail_only=True),
        dict(observation_issue='low_detail'), dict(picture_issue='dark'), dict(picture_issue='glare'),
        dict(picture_issue='foreground'), dict(picture_issue='other', visibility='detail'),
        dict(alarm=True, visibility='limited'), dict(follow_up=True, visibility='unknown'))]
    before = [dict(entry) for entry in blocked]
    allowed = [dict(secondary_score=.4), dict(secondary_score=.4, visibility='detail')]
    review.boost(None, *camera, blocked)
    verify.assert_not_called()
    review.boost(None, *camera, blocked + allowed)
    verify.assert_called_once()
    assert blocked == before
    assert predict.call_count == 2 and all(row['learned'] for row in allowed)


@pytest.mark.parametrize('flags', [dict(visibility='limited'), dict(visibility='unknown'),
                                   dict(picture_issue='dark'), dict(picture_issue='glare')])
def test_restricted_alarm_keeps_original_and_task(camera, flags):
    db = Mock()
    result = dict(reason='疑似烟雾', alarm=True, secondary_score=.6, **flags)
    review.register(db, *camera, 'signal', datetime.now(timezone.utc), Obj(id='photo', sha256='sha'),
                    result, dict(task_id='task'))
    frame = db.add.call_args.args[0]
    assert (frame.task_id, frame.data['photo'], frame.data['sha']) == ('task', 'photo', 'sha')
    assert frame.data['picture_issue'] == flags.get('visibility', flags.get('picture_issue'))
    assert frame.data['features'] == review._features(result, *camera)


def test_archived_quality_excludes_only_affected_capture_and_blocks_stale_release(camera, monkeypatch):
    watch, grant = camera
    stamp = grant.enabled_at
    db, p = Mock(), Obj(workspace_id=watch.workspace_id)
    records, audits = [], {}
    for key in ('legacy', 'restricted'):
        features = review._features(dict(smoke_probability=.4, secondary_score=.3), watch, grant)
        frame = Obj(workspace_id='ws', observed=stamp, signal=key, label='smoke',
                    data=dict(features=features, photo=key, sha=key))
        obs = Obj(id=key, workspace_id='ws', status='processed', entity_id='entity', source_id='source',
                  observed_at=stamp, created_at=stamp, data=dict(extractor_id='extractor', input_hash=key,
                  original_request={}, attributes=dict(smoke_probability=.4)))
        records.append((frame, Obj(id=key), obs))
        audits[key] = dict(watch='watch', endpoint='source', models=features['models'], secondary=.3,
                           review_features=digest(features), receipt=key)
    db.execute.return_value = records
    ticket = Obj(id='ticket', channel_id='camera', actor_id='operator', source_key='source',
                 request_key='watch:1', created_at=stamp, data=dict(receipt=dict(
                 request=dict(seconds=5, mode='automatic', kind='clip'), authority={})))

    def audit(db, actor, key, action):
        if action == 'industry.video.frame':
            return audits[key]
        return dict(app='app', release='release', image=key, sha=key, input_hash=key)

    monkeypatch.setattr('generic_agents.industry_incidents._frame_audit', audit)
    monkeypatch.setattr('generic_agents.services.scoped', lambda *_: ticket)
    monkeypatch.setattr('generic_agents.video_read_boundary.checked', lambda x: x)
    monkeypatch.setattr('generic_agents.industry_video.consent_matches', lambda *_: True)
    monkeypatch.setattr('generic_agents.industry_observation._reading', lambda *_, **kw: dict(
        metric_ok=True, startup_mode='automatic', verdict='unknown', invocation_id='invocation'))
    monkeypatch.setattr(review, '_image', lambda *_: None)
    monkeypatch.setattr(review.partition, 'links', lambda *_: [])
    train = Mock(return_value=dict(recommended=True, model={}, reason=''))
    monkeypatch.setattr(fire_learning, 'train', train)
    args = (db, p, grant, watch)
    candidate = dict(review._learn(*args, 1)[0])
    assert len(train.call_args.args[0]) == 2 and review._revalidated(*args, candidate)
    for issue in ('limited', 'unknown', 'lower', 'dark', 'glare', 'other'):
        audits['restricted']['picture_issue'] = issue
        assert not review._revalidated(*args, candidate)
        assert [row['frame_sha256'] for row in train.call_args.args[0]] == ['legacy']
    del audits['restricted']['picture_issue']
    frame = records[-1][0]
    frame.data['viewing'] = dict(visibility='limited')
    assert not review._revalidated(*args, candidate)
    del frame.data['viewing']
    frame.data['picture_issue'] = 'glare'
    assert not review._revalidated(*args, candidate)
    assert frame.label == 'smoke' and frame.data['photo'] == 'restricted'
