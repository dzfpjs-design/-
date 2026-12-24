"""Closed periods are distinct from current exposure and from fire-free labels."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_watch_coverage as clock, fire_watch_history as history
from generic_agents.db import engine
from generic_agents.models import Audit
from tests.test_fire_watch_coverage import EPOCH, sample_stream
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok


class Archive:
    def __init__(self):
        self.rows = []
        self.reads = 0

    def add(self, row):
        self.rows.append(row)

    def scalars(self, query):
        self.reads += 1
        return self.rows


def _open(at, previous=None, **changes):
    row = SimpleNamespace(id='watch', workspace_id='workspace', grant_id='grant',
                          channel_id='camera',actor_id='admin')
    row.data = dict(activation=previous.data['activation']+2 if previous else 1, grant=11,
                    started_at=at.isoformat(), proof='source', monitoring_consent='consent',
                    models=['first','second'], automation=17, continuous=True)
    row.data.update(changes)
    row.data['coverage'] = clock.begin(row.data,at)
    if previous:
        history.carry(row, previous.data)
    return row


def _close(db,row,end):
    closed = clock.summary(row.data,end,history=True)
    details = dict(revision=row.data['activation']+1, coverage=closed, channel=row.channel_id,
                   grant=row.grant_id)
    history.close(db,SimpleNamespace(workspace_id='workspace',user_id='admin'),row,details)


def _read(db,row,at):
    return history.summary(db,row,clock.summary(row.data,at,history=True))


def test_midnight_interruption_and_repeated_sessions():
    db = Archive()
    first = _open(EPOCH)
    _close(db,first,EPOCH+timedelta(seconds=1))
    second = _open(EPOCH+timedelta(seconds=4),first)
    _close(db,second,EPOCH+timedelta(seconds=5))
    third = _open(EPOCH+timedelta(seconds=7),second)
    at = EPOCH+timedelta(seconds=8)
    ordinary = clock.summary(third.data,at)
    assert history.summary(db,third,ordinary) == ordinary and not db.reads
    result = _read(db,third,at)
    assert db.reads == 1 and not result['previous_incomplete']
    latest, oldest = result['previous']
    assert [latest['pause_after_ms'],oldest['pause_after_ms']] == [2000,3000]
    assert [d['gap_ms'] for d in oldest['days']] == [500,500]
    assert result['today']['gap_ms'] == latest['days'][0]['gap_ms'] == 1000
    assert set(oldest) == {'since','as_of','pause_after_ms','days'}
    latest_day, initial_day = result['daily']
    assert latest_day['elapsed_ms']==latest_day['gap_ms']==2500
    assert latest_day['pause_ms']==5000 and latest_day['periods']==3
    assert initial_day['elapsed_ms']==500 and initial_day['pause_ms']==0


def test_pause_does_not_become_monitoring_time_even_across_a_whole_day():
    db = Archive()
    first = _open(EPOCH)
    _close(db,first,EPOCH+timedelta(milliseconds=300))
    resumed = EPOCH+timedelta(days=1,seconds=2)
    second = _open(resumed,first)
    report = _read(db,second,resumed+timedelta(seconds=2))
    new, off, old = report['daily']
    assert new['pause_ms']==1500 and old['pause_ms']==200
    assert off['pause_ms']==86_400_000 and off['periods']==off['gap_ms']==off['elapsed_ms']==0
    assert sum(d['elapsed_ms'] for d in report['daily'])==2300
    assert sum(d['pause_ms'] for d in report['daily'])==report['previous'][0]['pause_after_ms']


@pytest.mark.parametrize('change',[dict(grant=12),dict(models=['v2']),dict(automation=18),
                                   dict(proof='other'),dict(retain_before=True),
                                   dict(monitoring_consent='new')])
def test_different_scope_does_not_carry_references(change):
    db = Archive()
    initial = _open(EPOCH)
    _close(db,initial,EPOCH+timedelta(seconds=2))
    fresh = _open(EPOCH+timedelta(seconds=3),initial,**change)
    assert 'coverage_links' not in fresh.data
    result = _read(db,fresh,EPOCH+timedelta(seconds=4))
    assert result['previous_incomplete'] and not result['previous'] and not db.reads


def test_legacy_stop_missing_permission_proof_does_not_leak_after_restart():
    db = Archive()
    initial = _open(EPOCH)
    del initial.data['proof']
    _close(db,initial,EPOCH+timedelta(seconds=5))
    assert db.rows[0].data['coverage']['days']
    row = _open(EPOCH+timedelta(seconds=8),initial)
    result = _read(db,row,EPOCH+timedelta(seconds=9))
    assert result['previous_incomplete'] and not result['previous'] and not db.reads


def test_discard_corrupt_or_unknown_periods():
    db = Archive()
    first = _open(EPOCH)
    _close(db,first,EPOCH+timedelta(seconds=4))
    at = EPOCH + timedelta(seconds=7)
    for start in (1,5):
        current = _open(EPOCH+timedelta(seconds=start),first)
        if start==5:
            db.rows[0].data['coverage']['days'][0]['gap_ms'] += 1
        result = _read(db,current,at)
        assert result['previous_incomplete'] and not result['previous']
        assert result['today']['elapsed_ms'] == 1000*(7-start)
    for bad in (None,{},'bad',dict(scope=history._scope(first),records=[['invalid','hash']])):
        first.data['coverage_links'] = bad
        row = _open(at,first)
        result = _read(db,row,at)
        assert result['previous_incomplete'] and not result['previous']


def test_31_day_and_count_limits():
    db = Archive()
    row = _open(EPOCH)
    _close(db,row,EPOCH+timedelta(days=39))
    at = EPOCH+timedelta(days=40)
    row = _open(at,row)
    result = _read(db,row,at)
    assert result['previous_incomplete']
    prior, = result['previous']
    assert len(prior['days']) == 30
    assert prior['since']==(at+timedelta(milliseconds=500)-timedelta(days=31)).astimezone(clock._ZONE).isoformat()
    for i in range(10):
        _close(db,row,at+timedelta(seconds=i*2+1))
        row = _open(at+timedelta(seconds=i*2+2),row)
    result = _read(db,row,at+timedelta(seconds=21))
    assert result['previous_incomplete'] and len(result['previous']) == 8
    assert len(row.data['coverage_links']['records']) == 8
    assert all(x['pause_after_ms']==1000 for x in result['previous'])


def test_stop_restart_durable_and_scoped(client, station, monkeypatch):  # noqa: F811
    query,current,change = sample_stream(client,station,monkeypatch,failure=True)
    _ok(change('stop'))
    assert _ok(client.get(query))['rows'][0]['coverage'] is None
    prior = current()
    channel = prior['channels'][0]
    command = {k:prior[k] for k in ('version','grant_id','grant_version')}
    endpoint = query.split('?')[0]
    _ok(client.put(endpoint,json=dict(command,action='start',continuous=True,
                                     channel_id=channel['id'],monitoring_consent=channel['continuous_consent'])))
    engine().dispose()
    assert current.staff.get(query).status_code == 403
    assert 'previous' not in current()['coverage']
    def periods():
        return _ok(client.get(query))['rows'][0]['coverage']
    result = periods()
    assert not result['previous_incomplete']
    previous, = result['previous']
    assert sum(d['limited_ms'] for d in previous['days']) == 200
    assert sum(d['limited_ms'] for d in result['days']) == 0
    assert previous['pause_after_ms'] >= 0
    assert sum(d['limited_ms'] for d in result['daily'])==200
    assert sum(d['pause_ms'] for d in result['daily'])==previous['pause_after_ms']
    assert datetime.fromisoformat(previous['as_of']) <= datetime.fromisoformat(result['as_of'])
    with Session(engine()) as db:
        audit, = [r for r in db.scalars(select(Audit).filter_by(
            workspace_id=station[0],action='industry.video.stop')) if r.data.get('coverage')]
        assert audit.data['continuous'] and audit.data['coverage']['days']==previous['days']
        audit.data = {**audit.data, 'coverage_scope':'changed'}
        db.commit()
    assert periods()['previous_incomplete'] and not periods()['previous']


def test_cause_totals_across_upgrade_are_scoped_and_exclude_stopped_time():
    from tests.test_fire_watch_coverage import add, chunk, DETAIL
    db = Archive()
    start = EPOCH+timedelta(seconds=1)
    earlier = _open(start)
    earlier.data = add(earlier.data,chunk(start,[0,400]),[DETAIL,dict(view_changed=True)])
    earlier.data['coverage'].pop('reasons')  # Original stop report predates the breakdown.
    _close(db,earlier,start+timedelta(seconds=1))
    next_start = start+timedelta(seconds=3)
    current = _open(next_start,earlier)
    current.data = add(current.data,chunk(next_start,[0,300]),[DETAIL,dict(view_check='transition')])
    report = _read(db,current,next_start+timedelta(seconds=1))
    assert not report['previous_incomplete']
    assert 'reasons' not in report['previous'][0]['days'][0]
    day, = report['daily']
    assert day['pause_ms']==2000 and day['unverified_ms']==700
    assert day['reasons']==dict(legacy=400,transition=300) and day['gap_ms']==1300


def test_polling_before_first_watch_does_not_claim_missing_records():
    db = Archive()
    prior = SimpleNamespace(data=dict(activation=1,continuous=False))
    next_poll = _open(EPOCH,prior,continuous=False)
    next_poll.data.pop('coverage')
    first = _open(EPOCH+timedelta(seconds=1),next_poll)
    assert not _read(db,first,EPOCH+timedelta(seconds=2))['previous_incomplete']
    _close(db,first,EPOCH+timedelta(seconds=3))
    second = _open(EPOCH+timedelta(seconds=4),first)
    assert not _read(db,second,EPOCH+timedelta(seconds=5))['previous_incomplete']
    # Switching back to a poll after a continuous watch must not hide an older gap.
    resumed = _open(EPOCH+timedelta(seconds=6),first,continuous=False)
    resumed.data.pop('coverage')
    third = _open(EPOCH+timedelta(seconds=7),resumed)
    assert _read(db,third,EPOCH+timedelta(seconds=8))['previous_incomplete']
