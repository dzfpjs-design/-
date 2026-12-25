"""Real task workflow, with controlled alarm openings and no external dispatch."""
from hashlib import sha256
import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_task_models import FireDispatchGroup as Group, IndustryTask
from generic_agents.models import Audit
from tests import test_fire_camera_pairs as camera
from tests.test_fire_continuity import alarms
from tests.test_industry_tasks import _command, _post
from tests.test_setup_trial import _ok

pair, station, stream = camera.pair, camera.station, camera.stream
command = camera.command


def mark(pair, decision='same'):
    duty, _, base, older, newer, *_ = pair
    path = base+newer+'/camera-pairs/'+older
    view = _ok(duty.get(path))
    return path, _ok(duty.post(path, json=command(view, decision)))


def test_confirmation_reversible_and_preserves_every_alarm(pair, station):
    duty, other, base, older, newer, first, second = pair
    wid, url = station[:2]
    images = [base+older+'/frames/'+first, base+newer+'/frames/'+second]
    before = [sha256(duty.get(path).content).digest() for path in images]
    original = _ok(duty.get(base+newer))
    path, view = mark(pair)
    assert view.get('dispatch', {}).get('state') == 'available', original['alert']['stage']
    assert _ok(duty.get(url+'/alerts'))['total'] == 2
    assert other.post(path, json=command(_ok(other.get(path)), 'join')).status_code == 403
    body = command(view, 'join')
    joined = _ok(duty.post(path, json=body))
    assert joined['dispatch']['state'] == 'joined' and not joined['can_edit']
    engine().dispose()
    assert _ok(duty.post(path, json=body))==joined
    assert duty.post(path, json=command(joined,'undo')).status_code == 409
    assert duty.post(path, json={**body,'decision':'split'}).status_code == 409
    assert _ok(duty.get(url+'/alerts'))['total'] == 1
    for bucket, ids in [('all',{older,newer}), ('open',{older}), ('mine',{older}), ('completed',set())]:
        page = _ok(duty.get(url+'/tasks?bucket='+bucket))
        assert {r['id'] for r in page['items']} == ids
    secondary = _ok(duty.get(base+newer))
    assert not secondary['alert']['waiting'] and not secondary['can_handle']
    assert secondary['dispatch_group']['primary']==older and secondary['status']=='pending'
    assert _ok(duty.get(base+older))['dispatch_group']['secondary']==newer
    for row in [original,secondary]:
        assert duty.post(base+newer, json=_command(row,'accept')).status_code==409
    assert alarms(wid)=={first:older,second:newer}
    assert [sha256(duty.get(path).content).digest() for path in images] == before
    assert duty.get(base+older+'/frames/'+second).status_code == 404
    assert other.post(path,json=command(_ok(other.get(path)),'split')).status_code==403
    split=command(joined,'split')
    unlinked=_ok(duty.post(path,json=split))
    assert unlinked['decision']=='same' and unlinked['dispatch']['state']=='available'
    assert _ok(duty.post(path,json=split))==unlinked
    assert _ok(duty.post(path,json=body))==unlinked
    assert duty.post(path,json={**body,'request_id':str(uuid4())}).status_code==409
    assert _ok(duty.get(url+'/alerts'))['total']==2
    assert _ok(duty.get(base+newer))['can_handle']
    with Session(engine()) as db:
        assert db.scalar(select(Group)) is None
        assert db.get(IndustryTask,newer).history == []
        events = list(db.scalars(select(Audit.action).filter_by(workspace_id=wid,object_id=newer)
                      .where(Audit.action.in_(['industry.fire.joined','industry.fire.split'])).order_by(Audit.created_at)))
        assert events == ['industry.fire.joined','industry.fire.split']


def test_three_intakes_do_not_silently_merge(pair,station,stream):
    duty, _, base, older, middle, _, _ = pair
    wid,observe = stream
    third = observe(70,box=(.18,.1,.29,.25))
    bindings = alarms(wid)
    newer = bindings[third]
    assert len({older,middle,newer})==3
    endpoint = station[1]+'/alerts'

    def waiting():
        engine().dispose()
        items = _ok(duty.get(endpoint))['items']
        return {item['id']:item['alert']['deadline_at'] for item in items}

    before = waiting()
    assert set(before)=={older,middle,newer} and all(before.values())
    first,left = mark(pair)
    second = base+middle+'/camera-pairs/'+newer
    right = _ok(duty.post(second,json=command(_ok(duty.get(second)))))
    assert left['dispatch']['state']==right['dispatch']['state']=='available'
    assert waiting()==before
    assert duty.post(second,json=command(left,'join')).status_code==409
    joined = _ok(duty.post(first,json=command(left,'join')))
    assert waiting()=={t:before[t] for t in (older,newer)}
    assert duty.post(second,json=command(right,'join')).status_code==409
    saved = _ok(duty.get(second))
    assert saved['decision']=='same' and not saved.get('dispatch')
    assert duty.post(second,json=command(saved,'join')).status_code==409
    assert _ok(duty.get(base+newer))['can_handle']
    assert duty.get(base+older+'/camera-pairs/'+newer).status_code==404
    _ok(duty.post(first,json=command(joined,'split')))
    after = waiting()
    assert set(after)==set(before) and after[newer]==before[newer] and after[older]==before[older]
    assert _ok(duty.get(second))['dispatch']['state']=='available'
    assert alarms(wid)==bindings


@pytest.mark.parametrize('decision', ['same', 'different'])
def test_label_or_stale_confirmation_cannot_hide_an_accepted_call(pair, station, decision):
    duty, _, base, _, newer, *_ = pair
    path, view = mark(pair, decision)
    if decision == 'different':
        assert 'dispatch' not in view
        assert duty.post(path, json=command(view, 'join')).status_code == 409
    _post(duty, base+newer, _ok(duty.get(base+newer)), 'accept')
    assert duty.post(path, json=command(view, 'join')).status_code == 409
    assert 'dispatch' not in _ok(duty.get(path))
    assert not _ok(duty.get(base+newer)).get('dispatch_group')
    assert len(_ok(duty.get(station[1]+'/tasks?bucket=open'))['items']) == 2


def test_stop_blocks_new_join_but_not_recovery_and_retry(pair, station):
    duty, _, base, older, newer, *_ = pair
    path, view = mark(pair)
    join = command(view, 'join')
    _ok(duty.post(path, json=join))
    _ok(station[3]('stop'))
    engine().dispose()
    updated = _ok(duty.post(path, json=join))
    assert not updated['items'] and updated['dispatch']['state'] == 'joined'
    for key in (older, newer):
        assert _ok(duty.get(base+key))['dispatch_group']['can_split']
    split = _ok(duty.post(path, json=command(updated, 'split')))
    assert 'dispatch' not in split and split['decision'] == 'same'
    assert duty.post(path, json=command(split, 'join')).status_code == 409
    assert _ok(duty.get(station[1]+'/alerts'))['total'] == 2


def test_first_accepts_second_restores_original_deadline_and_escalates_once(pair, station):
    from generic_agents import models
    from generic_agents.industry_worker import process_workspace

    duty, _, base, older, newer, *_ = pair
    wid, url = station[:2]
    deadline = _ok(duty.get(base+newer))['alert']['deadline_at']
    path, view = mark(pair)
    joined = _ok(duty.post(path, json=command(view, 'join')))
    _post(duty, base+older, _ok(duty.get(base+older)), 'accept')
    assert duty.post(path, json=command(joined, 'split')).status_code == 409
    models.datetime.elapsed = 220
    process_workspace(wid)
    assert _ok(duty.get(url+'/alerts'))['total'] == 0
    assert not _ok(duty.get(base+newer))['alert']['escalated']
    _ok(duty.post(path, json=command(_ok(duty.get(path)), 'split')))
    process_workspace(wid)
    process_workspace(wid)
    restored = _ok(duty.get(base+newer))['alert']
    assert restored['waiting'] and restored['deadline_at'] == deadline and restored['escalated']
    assert _ok(duty.get(url+'/alerts'))['total'] == 1
    with Session(engine()) as db:
        assert list(db.scalars(select(Audit.object_id).filter_by(
            workspace_id=wid, action='industry.alert.escalated'))) == [newer]


def test_competing_confirmations_from_both_sides_have_one_winner(pair, station):
    from concurrent.futures import ThreadPoolExecutor

    duty, _, base, older, newer, *_ = pair
    path, view = mark(pair)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(duty.post, endpoint, json=command(view, 'join'))
                for endpoint in (path, base+older+'/camera-pairs/'+newer)]
        assert sorted(job.result(timeout=12).status_code for job in jobs) == [200, 409]
    assert _ok(duty.get(station[1]+'/alerts'))['total'] == 1
    with Session(engine()) as db:
        assert list(db.scalars(select(Group.secondary_id))) == [newer]
        assert list(db.scalars(select(Audit.object_id).filter_by(
            workspace_id=station[0], action='industry.fire.joined'))) == [newer]


def test_role_can_restore_without_reading_restricted_evidence(pair, station, monkeypatch):
    from fastapi import HTTPException
    from generic_agents import fire_camera_pairs as pairs

    duty, other, _, _, _, *_ = pair
    path, view = mark(pair)
    joined = _ok(duty.post(path, json=command(view, 'join')))

    def deny(*args):
        raise HTTPException(403, '原图已不可见')

    def unexpected(*args):
        pytest.fail('must not access any photo')

    monkeypatch.setattr(pairs, 'require_evidence', deny)
    monkeypatch.setattr(pairs, '_picture', unexpected)
    safe = _ok(duty.get(path))
    assert not safe['items'] and not safe['can_edit'] and safe['dispatch']['can_change']
    assert duty.post(path, json=command(joined, 'split')).status_code == 409
    assert other.post(path, json=command(_ok(other.get(path)), 'split')).status_code == 403
    assert duty.post(path, json=command(safe, 'join')).status_code == 403
    body = command(safe, 'split')
    for _ in range(2):
        saved = _ok(duty.post(path, json=body))
        assert not saved['items'] and not saved.get('dispatch')
    assert duty.get(path).status_code == 403
    assert _ok(duty.get(station[1]+'/alerts'))['total'] == 2


@pytest.mark.parametrize('moved', [False, True])
def test_confirmed_pair_only_follows_an_unbroken_camera_track(pair, station, stream, moved):
    duty, _, base, older, newer, first, second = pair
    wid, observe = stream
    path, view = mark(pair)
    _ok(duty.post(path, json=command(view, 'join')))
    signal = observe(225, box=(.35, .6, .47, .72) if moved else (.7, .1, .8, .2))
    links = alarms(wid)
    assert links[first] == older and links[second] == newer
    if moved:
        assert links[signal] not in (older, newer)
    else:
        assert links[signal] == older
        assert duty.get(base+older+'/frames/'+second).status_code == 404
    assert _ok(duty.get(station[1]+'/alerts'))['total'] == (2 if moved else 1)


def test_joined_cameras_need_independent_tracks_and_same_camera_receipts(client, station, stream, monkeypatch):
    from generic_agents import industry_video_worker as worker, models
    from sqlalchemy import func, update
    from tests.test_fire_cross_camera import two_sources, picture
    from tests.test_industry_video import process

    wid, url = station[:2]
    box = [.1, .2, .3, .4]
    monkeypatch.setattr(worker, 'infer', lambda *args: [dict(
        smoke_probability=.81, secondary_score=.9, alarm=True, follow_up=True,
        follow_up_box=box, box=box, category='alert', reason='监测结果')])
    duty, base, older, newer, _ = two_sources(client, station, monkeypatch)
    path = base+newer+'/camera-pairs/'+older
    saved = _ok(duty.post(path, json=command(_ok(duty.get(path)))))
    assert saved['cross_camera']
    _ok(duty.post(path, json=command(saved, 'join')))
    original = alarms(wid)
    models.datetime.elapsed = 190
    monkeypatch.setattr(worker, 'capture', lambda g, c, *args: [
        (models.now(), picture(100 if c.path == 'hill' else 220))])
    for _ in range(2):
        assert worker.watch_once(wid)
        with Session(engine()) as db, db.begin():
            db.execute(update(models.Job).filter_by(workspace_id=wid, status='queued',
                kind='process_observation').values(available_at=func.clock_timestamp()))
        process(wid)
    links = alarms(wid)
    assert len(links) == 4
    assert {key: links[key] for key in original} == original
    assert {links[key] for key in links.keys()-original.keys()} == {older}
    assert _ok(duty.get(url+'/alerts'))['total'] == 1


def check_restart(wid, base, duty, older, newer, *, joined):
    """A fresh service process must see the saved dispatch state with the same signed-in account."""
    import json
    import subprocess
    import sys
    from generic_agents.config import settings

    script = """
import json, sys
from fastapi.testclient import TestClient
from generic_agents.api import app
from tests.test_fire_cross_camera_browser import isolated

isolated()
wid, base, cookies, older, newer, joined = json.load(sys.stdin)
with TestClient(app, cookies=cookies, headers={'X-Workspace-ID': wid}) as client:
    for key in (older, newer):
        detail = client.get(base+key).json()
        assert bool(detail.get('dispatch_group')) == joined
        assert detail['alert']['waiting'] == (key == older or not joined)
    saved = client.get(base+older+'/camera-pairs/'+newer).json()
    assert saved['decision'] == 'same'
    assert (saved['dispatch']['state'] == 'joined') == joined
    assert len(saved['items']) == 2
"""
    payload = json.dumps([wid, base, dict(duty.cookies), older, newer, joined])
    subprocess.run([sys.executable, '-B', '-c', script], input=payload, text=True, check=True, timeout=45,
                   env=dict(os.environ, GA_STORAGE_DIR=str(settings().storage_dir)))


@pytest.mark.skipif(os.getenv('GA_DISPATCH_DESK') != '1', reason='Requires isolated database and local models')
def test_fresh_process_after_join_and_split(client, account, monkeypatch):
    from contextlib import contextmanager
    from generic_agents import industry_video_worker as worker
    from tests.test_fire_cross_camera import two_sources
    from tests.test_industry_video import _station

    # Synthetic alarms, with the real service clock and configured model identities.
    with contextmanager(_station)(client, account) as live:
        monkeypatch.setattr(worker, 'infer', lambda *a: [dict(smoke_probability=.81, secondary_score=.9,
            alarm=True, follow_up=True, category='broad', reason='云雾干扰待核实')])
        duty, base, older, newer, _ = two_sources(client, live, monkeypatch)
        path = base+newer+'/camera-pairs/'+older
        view = _ok(duty.post(path, json=command(_ok(duty.get(path)))))
        for action in ('join', 'split'):
            view = _ok(duty.post(path, json=command(view, action)))
            check_restart(live[0], base, duty, older, newer, joined=action == 'join')
