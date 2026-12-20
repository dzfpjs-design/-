"""Status at fleet scale. Synthetic isolated grants, real authorization and repository queries."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
from time import monotonic

import pytest
from sqlalchemy import event,select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents import industry_video as video
from generic_agents.industry_observation import IndustryObservationGrant as Grant,_pins
from generic_agents.models import Entity,MediaGateway,MediaChannel,now
from generic_agents.security import Principal
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok


def populate(workspace,total):
    with Session(engine()) as db, db.begin():
        watch = db.scalar(select(video.IndustryVideoWatch).filter_by(workspace_id=workspace))
        grant = db.get(Grant,watch.grant_id)
        p = Principal(watch.actor_id,workspace,'admin','')
        original = db.get(Entity,grant.entity_id)
        gateway = db.get(MediaGateway,db.get(MediaChannel,watch.channel_id).gateway_id)
        for i in range(2,total+1):
            name = f'巡护点{i:03}'
            site = Entity(workspace_id=workspace,namespace=original.namespace,entity_type=original.entity_type,
                          external_id=name,schema_capability_id=original.schema_capability_id,
                          data=dict(original.data,name=name))
            channel = MediaChannel(workspace_id=workspace,gateway_id=gateway.id,path=f'ridge{i:03}',
                                   data=dict(name=f'林道{i:03}',read_authorized=True,generation=1))
            db.add_all((site,channel))
            db.flush()
            subject,pin = _pins(db,p,site.id,grant.source_id,grant.extractor_id,'camera')
            binding = Grant(workspace_id=workspace,app_id=grant.app_id,release_id=grant.release_id,
                entity_id=site.id,source_id=grant.source_id,extractor_id=grant.extractor_id,actor_id=p.user_id,
                enabled_at=now(),bound=True,data=dict(grant.data,pin=pin,subject=subject))
            db.add(binding)
            db.flush()
            proof = video.authority(db,p,channel,gateway,'automatic')
            assert proof['scope']=='standalone_source_validation'
            data = dict(watch.data,grant=binding.version,proof=video.digest(proof),endpoint=proof['source_key'],
                        monitoring_consent=video._consent(binding,proof,watch.data.get('continuous',False)))
            if i==293:
                stamp = now().isoformat()
                data.update(analyzed_through=stamp,latest=dict(at=stamp,count=5,score=.02,alarm=False,
                            reason='未见明显烟雾',visibility='detail',camera_fault='frozen'))
            if i==294:
                data['issue']='视频中断'
            db.add(video.IndustryVideoWatch(workspace_id=workspace,grant_id=binding.id,actor_id=p.user_id,
                channel_id=channel.id,due=now()+timedelta(seconds=45),enabled=True,data=data))


def measure(client,url):
    queries = 0
    def count(*args):
        nonlocal queries
        queries += 1
    target = engine()
    event.listen(target,'before_cursor_execute',count)
    try:
        started = monotonic()
        response = client.get(url)
        elapsed = monotonic()-started
    finally:
        event.remove(target,'before_cursor_execute',count)
    assert 'no-store' in response.headers['cache-control']
    rows = _ok(response)['rows']
    print('watch',len(rows),'statements',queries,'bytes',len(response.content),
          'seconds',round(elapsed,3),'choices',sum(len(r['channels']) for r in rows),flush=True)
    return rows,queries


@pytest.mark.skipif(os.getenv('GA_WATCH_FLEET')!='1',reason='Isolated 295-row status benchmark')
def test_fleet_refresh(client,station):  # noqa: F811
    wid,url,*_ = station
    populate(wid,295)
    engine().dispose()
    rows,n = measure(client,url+'/video-watch')
    assert len(rows)==len({r['channel_id'] for r in rows})==295
    assert all(r['active'] and r['current'] for r in rows)
    # Two live channel checks per path, bounded grant lookups for the whole page.
    assert n <= 2*len(rows)+35
    assert all(len(r['channels'])==1 and r['channels'][0]['id']==r['channel_id'] for r in rows)


@pytest.mark.skipif(os.getenv('GA_WATCH_FLEET')!='1' or not os.getenv('GA_PLAYWRIGHT_PYTHON'),
                    reason='Requires built workbench, isolated 295-row workspace and Chromium')
def test_fleet_desk(station,account,monkeypatch,tmp_path):  # noqa: F811
    from tests.test_fire_hint_browser import _workbench
    populate(station[0],295)
    with _workbench(station,monkeypatch) as desk:
        args=[desk,account[0],account[1],str(tmp_path)]
        subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],str(Path(__file__).with_name('fire_fleet_screen.py'))],
                       input=json.dumps(args),text=True,check=True,timeout=125)


def test_compact_rebind_and_revocation(client,station):  # noqa: F811
    wid,base,*_ = station
    populate(wid,14)
    url = base+'/video-watch'

    def status(target=None):
        params = dict(compact=True)
        if target:
            params['select_for'] = target
        return {r['grant_id']:r for r in _ok(client.get(url,params=params))['rows']}

    def command(row,channel=None,consent=None):
        payload = {key:row[key] for key in ('version','grant_version','grant_id')}
        payload['action'] = 'stop'
        if channel:
            payload.update(action='start',channel_id=channel['id'],
                           monitoring_consent=consent or channel['monitoring_consent'])
        return client.put(url,json=payload)

    items = status()
    a,b,*others = list(items)
    _ok(command(items[a]))
    _ok(command(items[b]))
    assert all(r['choose_channel'] and not r['channels'] for r in status().values() if not r['active'])
    left,right = status(a),status(b)
    assert not left[b]['channels'] and not right[a]['channels']
    options = {c['id']:c for c in left[a]['channels']}
    assert set(options)=={items[a]['channel_id'],items[b]['channel_id']}
    other = next(c for c in right[b]['channels'] if c['id']==items[b]['channel_id'])
    new = options[other['id']]
    assert command(left[a],new,other['monitoring_consent']).status_code==409
    _ok(command(left[a],new))
    assert command(right[b],other).status_code==409
    engine().dispose()
    rows = status(b)
    assert rows[a]['current'] and rows[a]['channel_id']==items[b]['channel_id']
    assert [c['id'] for c in rows[b]['channels']]==[items[a]['channel_id']]
    with Session(engine()) as db, db.begin():
        for ident in (items[a]['channel_id'],items[b]['channel_id']):
            channel = db.get(MediaChannel,ident)
            channel.data = dict(channel.data,read_authorized=False)
    after = status(b)
    assert after[a]['active'] and not after[a]['current'] and not after[a]['channels']
    assert not after[b]['channels'] and after[b]['all_in_use']
    assert all(after[k]['current'] for k in others)
    assert command(rows[b],rows[b]['channels'][0]).status_code in (403,409)
    _ok(command(after[a]))
    assert not status()[a]['active']


@pytest.mark.skipif(os.getenv('GA_WATCH_FLEET')!='1', reason='Isolated fleet, synthetic coverage counters')
def test_month_for_one_continuous_channel_among_295(client, station):  # noqa: F811
    """Query and authorization load only. This does not start 295 camera streams."""
    from generic_agents.fire_watch_coverage import begin
    from tests.test_fire_continuous_watch import start
    wid, current, _ = start(client, station)
    endpoint = station[1]+'/video-watch?compact=true'
    grant = current()['grant_id']
    populate(wid, 295)
    with Session(engine()) as db, db.begin():
        at = now() - timedelta(days=32)
        for number, row in enumerate(db.scalars(select(video.IndustryVideoWatch).filter_by(workspace_id=wid))):
            data = dict(row.data, started_at=at.isoformat())
            ledger = begin(data, at)
            ledger['through'] += 32*86400000
            today = (ledger['through']+8*3600000)//86400000
            ledger['totals'] = {str(today-d):[42000000+number, 0, 60000, 0] for d in range(1, 31)}
            row.data = dict(data, coverage=ledger)
    engine().dispose()
    status, original = measure(client, endpoint)
    assert len(status)==295 and len({r['grant_id'] for r in status})==295
    assert all(r['current'] and r['continuous'] and 'days' not in r['coverage'] for r in status)
    detail, expanded = measure(client, endpoint+'&coverage_for='+grant)
    assert expanded <= original + 1 and len(detail)==295
    assert original <= 2*len(detail)+35
    selected, = [r for r in detail if 'days' in r['coverage']]
    assert selected['grant_id']==grant and len(selected['coverage']['days'])==31
    assert all(day['clear_ms'] >= 42000000 for day in selected['coverage']['days'][1:])


def test_batch_validation_is_current_scoped_and_matches_individual_permissions(client, station):  # noqa: F811
    from generic_agents.models import Capability, Membership, Workspace
    wid, url, *_ = station
    populate(wid, 7)
    endpoint = url+'/video-watch?compact=true'

    def status():
        engine().dispose()
        return {r['grant_id']:r for r in _ok(client.get(endpoint))['rows']}

    original = status()
    assert len(original) == 7 and all(r['current'] for r in original.values())
    with Session(engine()) as db, db.begin():
        grants = [db.get(Grant, key) for key in original]
        g, expired, unpinned, lost, other, wrong, good = grants
        actor = db.scalar(select(Membership).where(
            Membership.workspace_id == wid, Membership.role == 'operator'))
        p = Principal(g.actor_id, wid, 'admin', '')
        g.actor_id = actor.user_id
        db.get(Entity, expired.entity_id).valid_until = now() - timedelta(minutes=1)
        unpinned.data = dict(unpinned.data, pin='bad')
        lost.bound = False
        neighbor = Workspace(name='隔离工作区')
        db.add(neighbor)
        db.flush()
        db.get(Entity, other.entity_id).external_id = '变更后机位'
        wrong.data = dict(wrong.data, business_keys=['unavailable'])
        for grant in grants:
            watch = db.scalar(select(video.IndustryVideoWatch).filter_by(grant_id=grant.id))
            watch.data = dict(watch.data, latest={'score':.87})
        db.flush()
        app = video.load_app(db, p, url.rsplit('/', 1)[1])
        foreign = Principal(g.actor_id, neighbor.id, 'admin', '')
        assert video._overview_grants(db, foreign, app, grants, {}) == (set(), {})
        expected = {grant.id for grant in grants if video.eligible(db, p, app, grant)}
        assert expected == {good.id}
        cap_id = good.source_id
        good_id = good.id
    refreshed = status()
    assert refreshed.keys() == original.keys()
    assert {k for k, r in refreshed.items() if r['current']} == expected
    for k, row in refreshed.items():
        if k == good_id:
            assert row['latest']['score'] == .87
        else:
            assert row['active'] and not row['channels'] and not row['latest'] and not row['review_scope']
    with Session(engine()) as db, db.begin():
        source = db.get(Capability, cap_id)
        source.data = dict(source.data, description='未复核的变更')
    assert not any(r['current'] or r['latest'] for r in status().values())
