"""Camera pair decisions belong to the two tasks, not the field evidence."""
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.models import Audit
from tests.test_fire_continuity import alarms, stream
from tests.test_industry_video import station
from tests.test_industry_tasks import _post
from tests.test_setup_trial import _ok


def command(view, decision='same'):
    return dict(request_id=str(uuid4()), token=view['token'], decision=decision)


@pytest.fixture
def pair(stream, station, client):
    wid, observe = stream
    _, url, current, _, _ = station
    first = observe(0)
    second = observe(35, box=(.7, .1, .8, .2))
    opening = alarms(wid)
    assert len(opening) == 2 and opening[first] != opening[second]
    older, newer = opening[first], opening[second]
    path = url+'/tasks/'
    read = _ok(client.get(path+newer))
    duty, other = (client, current.staff) if read['can_handle'] else (current.staff, client)
    return duty, other, path, older, newer, first, second


def test_inbox_distinguishes_pending_frames_without_linking_or_accepting(pair, station):
    duty, _, _, older, newer, _, _ = pair
    endpoint = station[1]+'/alerts'
    for _ in range(2):
        engine().dispose()
        feed = _ok(duty.get(endpoint))
        items = {item['id']:item for item in feed['items']}
        assert feed['total']==2 and set(items)=={older,newer}
        assert 'camera_gap_seconds' not in items[older]
        assert 35<=items[newer]['camera_gap_seconds']<40
        assert all('display_token' in i for i in items.values())
    _ok(station[3]('stop'))
    assert not any('camera_gap_seconds' in i for i in _ok(duty.get(endpoint))['items'])


def test_signed_opening_is_not_skipped_to_make_new_inbox_pair(pair,stream,station):
    duty, _, path, oldest, middle, _, _ = pair
    wid, observe = stream
    last = observe(70,box=(.18,.1,.29,.25))
    newest = alarms(wid)[last]
    endpoint = station[1]+'/alerts'
    shown = {i['id']:i for i in _ok(duty.get(endpoint))['items']}
    assert len(shown)==3 and shown[newest]['camera_gap_seconds']>=35
    _post(duty, path+middle, _ok(duty.get(path+middle)), 'accept')
    engine().dispose()
    after = {i['id']:i for i in _ok(duty.get(endpoint))['items']}
    assert set(after)=={oldest,newest} and not any('camera_gap_seconds' in i for i in after.values())


def test_inbox_uses_intake_order_for_out_of_order_captures(pair,stream,station):
    from datetime import timedelta
    from generic_agents.industry_task_models import IndustryTask
    duty, _, path, older, newer, _, _ = pair
    with Session(engine()) as db,db.begin():
        db.get(IndustryTask,older).created_at = db.get(IndustryTask,newer).created_at+timedelta(milliseconds=50)
    feed = {i['id']:i for i in _ok(duty.get(station[1]+'/alerts'))['items']}
    comparison, = _ok(duty.get(path+older))['incident_evidence']['camera_pairs']
    assert comparison['capture_reversed'] and feed[older]['capture_reversed']
    assert feed[older]['camera_gap_seconds']==comparison['seconds']
    assert 'camera_gap_seconds' not in feed[newer]


def test_unconfirmed_picture_stays_marked_on_both_comparisons(pair,stream):
    duty, _, path, older, newer, first, _ = pair
    wid, _ = stream
    with Session(engine()) as db, db.begin():
        log = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=first,action='industry.video.frame'))
        log.data = dict(log.data,view_unverified=True,picture_issue='limited')
    for task,peer in ((newer,older),(older,newer)):
        view = _ok(duty.get(path+task+'/camera-pairs/'+peer))
        assert [item['frame'] for item in view['items'] if item['view_changed']]==[first]
        assert view['items'][0]['view_reason']=='unverified'
        assert 'view_reason' not in view['items'][1]


@pytest.fixture
def rapid_pair(client,station,monkeypatch):
    """The capture interval is independent of processing speed and queue delays."""
    from datetime import timedelta
    from hashlib import sha256
    import time
    from generic_agents import industry_video_worker as worker
    from generic_agents.models import now
    from tests.test_fire_continuous_watch import picture,start
    from tests.test_industry_video import process

    wid,current,_ = start(client,station)
    samples = [picture('red')[0][1],picture('blue')[0][1]]
    def capture(g,c,deadline,validate,submit):
        begin = now()
        second = begin+timedelta(milliseconds=267)
        time.sleep(.27)
        for t,raw in zip((begin,second),samples,strict=True):
            validate()
            submit([(t,raw)])
            process(wid)

    def infer(batch,*args):
        initial = batch[0][1]==samples[0]
        box = [.1,.1,.5,.6] if initial else [.54,.1,.99,.6]
        return [dict(smoke_probability=.72,secondary_score=.66,alarm=True,follow_up=True,
                     category='broad',reason='疑似烟雾',box=box,follow_up_box=box,
                     **({'view_check':'unconfirmed'} if initial else {'view_changed':True}))]

    monkeypatch.setattr(worker,'read_segment',capture)
    monkeypatch.setattr(worker,'infer',infer)
    assert worker.watch_once(wid)
    engine().dispose()
    with Session(engine()) as db:
        events = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.alert.created')
                            .order_by(Audit.created_at)).all()
        first, second = events
    path = station[1]+'/tasks/'
    older,newer = first.object_id,second.object_id
    duty = client if _ok(client.get(path+newer))['can_handle'] else current.staff
    return ((duty,None,path,older,newer,first.data['signal_id'],second.data['signal_id']),
            [sha256(v).hexdigest() for v in samples])


def test_subsecond_interval_is_not_a_dispatch_decision(rapid_pair,station):
    (duty,_,path,older,newer,first,second),_ = rapid_pair
    feed = {item['id']:item for item in _ok(duty.get(station[1]+'/alerts'))['items']}
    assert set(feed)=={older,newer} and 'camera_gap_ms' not in feed[older]
    assert feed[newer]['camera_gap_ms']==267 and feed[newer]['camera_gap_seconds']==0
    for task,peer in ((older,newer),(newer,older)):
        hint, = _ok(duty.get(path+task))['incident_evidence']['camera_pairs']
        assert hint['seconds']==0 and hint['camera_gap_ms']==267
        view = _ok(duty.get(path+task+'/camera-pairs/'+peer))
        assert view['camera_gap_ms']==267 and not view['decision'] and 'dispatch' not in view
        assert [(f['frame'],f['view_reason']) for f in view['items']]==[(first,'unverified'),(second,'changed')]
    assert _ok(duty.get(station[1]+'/alerts'))['total']==2


def test_subsecond_comparison_skips_different_cameras_and_unavailable_photos():
    from datetime import timedelta
    from types import SimpleNamespace
    from generic_agents.fire_camera_pairs import _ordering
    from generic_agents.models import now
    t = now()
    a = (None,SimpleNamespace(source_id='a',observed_at=t))
    b = (None,SimpleNamespace(source_id='a',observed_at=t+timedelta(microseconds=999)))
    assert _ordering(b,a)=={'capture_reversed':True,'camera_gap_ms':0}
    assert not _ordering(a,b,precise=False)
    b[1].source_id='b'
    assert not _ordering(b,a)


def test_paired_review_persists_without_borrowing_or_signing(pair, stream, station):
    duty, other, path, older, newer, first, second = pair
    wid, _ = stream
    url = station[1]
    previous = path+newer+'/camera-pairs/'+older
    following = path+older+'/camera-pairs/'+newer
    read = _ok(duty.get(path+newer))
    item, = read['incident_evidence']['camera_pairs']
    assert item['peer'] == older and item['direction'] == 'previous' and 34 <= item['seconds'] <= 40
    fresh = duty.get(previous)
    assert 'no-store' in fresh.headers['Cache-Control']
    view = _ok(fresh)
    assert view['can_edit'] and not view['decision']
    assert [(v['task'], v['frame']) for v in view['items']] == [(older,first), (newer,second)]
    assert duty.get(path+older+'/frames/'+second).status_code == 404
    assert duty.get(path+newer+'/frames/'+first).status_code == 404
    rival = _ok(other.get(previous))
    assert not rival['can_edit']
    assert other.post(previous,json=command(rival)).status_code == 403
    assert duty.get(path+older+'/camera-pairs/'+older).status_code == 404
    assert duty.get(path+older+'/camera-pairs/'+str(uuid4())).status_code == 404
    body = command(view)
    marked = _ok(duty.post(previous,json=body))
    assert marked['decision'] == 'same' and marked['decided_at']
    engine().dispose()
    assert _ok(duty.get(following)) == marked
    assert _ok(duty.post(previous,json=body)) == marked
    assert duty.post(previous,json=command(view,'different')).status_code == 409
    assert duty.post(previous,json={**body,'decision':'different'}).status_code == 409
    assert duty.post(previous,json=command(marked,'different')).status_code == 409
    assert _ok(duty.get(url+'/alerts'))['total'] == 2
    assert alarms(wid) == {first:older,second:newer}
    for task, frame in [(older, first), (newer, second)]:
        result = _ok(duty.get(path+task))
        assert result['alert']['waiting']
        evidence = result['incident_evidence']
        assert [v['frame'] for v in evidence['items'] if v.get('triggered')] == [frame]
        assert evidence['camera_pairs'][0]['decision'] == 'same'
        if task == newer:
            assert evidence['token'] == read['incident_evidence']['token']
    cleared = _ok(duty.post(following,json=command(marked,'undo')))
    assert not cleared['decision'] and not cleared['decided_at'] and cleared['token'] != view['token']
    assert _ok(duty.post(previous,json=body)) == cleared
    changed = _ok(duty.post(previous,json=command(cleared,'different')))
    assert changed['decision'] == 'different'
    _post(duty, path+older, _ok(duty.get(path+older)), 'accept')
    assert duty.post(previous,json=command(changed,'undo')).status_code == 409
    item, = _ok(duty.get(url+'/alerts'))['items']
    assert item['id'] == newer and item['alert']['waiting']
    with Session(engine()) as db:
        rows = db.scalars(select(Audit).filter_by(workspace_id=wid,object_id=newer,
                    action='industry.camera.compared').order_by(Audit.created_at)).all()
        assert [r.data['decision'] for r in rows] == ['same','undo','different']
        assert all(r.data['frames'] == [first,second] for r in rows)



def test_old_receipt_and_new_authorization_never_form_a_pair(stream, station, client):
    wid, observe = stream
    _, url, _, change, _ = station
    first = observe(0)
    _ok(change('stop'))
    _ok(change('start'))
    second = observe(35)
    task = url+'/tasks/'+alarms(wid)[second]
    assert not any('camera_gap_seconds' in i for i in _ok(client.get(url+'/alerts'))['items'])
    assert not _ok(client.get(task))['incident_evidence'].get('camera_pairs')
    assert client.get(task+'/camera-pairs/'+alarms(wid)[first]).status_code == 404


def test_expired_opening_hides_new_comparison(stream, station, client):
    wid, observe = stream
    first = observe(0)
    second = observe(400, box=(.63,.3,.81,.55))
    tasks = alarms(wid)
    path = station[1]+'/tasks/'+tasks[second]
    assert not any('camera_gap_seconds' in i for i in _ok(client.get(station[1]+'/alerts'))['items'])
    assert tasks[second] != tasks[first]
    assert not _ok(client.get(path))['incident_evidence'].get('camera_pairs')
    assert not _ok(client.get(path+'/camera-pairs/'+tasks[first]))['items']


def test_missing_original_blocks_new_decision_but_allows_correction(pair, stream):
    duty, _, path, older, newer, first, second = pair
    url = path+newer+'/camera-pairs/'+older
    result = _ok(duty.post(url,json=command(_ok(duty.get(url)))))
    with Session(engine()) as db, db.begin():
        old = db.scalar(select(Audit).filter_by(workspace_id=stream[0],object_id=first,
                        action='industry.video.frame'))
        old.data = {**old.data,'receipt':str(uuid4())}
    engine().dispose()
    gone = _ok(duty.get(url))
    assert not gone['items'] and gone['decision'] == 'same'
    assert duty.post(url,json=command(result,'undo')).status_code == 409
    cleared = _ok(duty.post(url,json=command(gone,'undo')))
    assert not cleared['items'] and not cleared['decision']
    assert duty.post(url,json=command(cleared)).status_code == 409
    assert alarms(stream[0]) == {first:older,second:newer}


def test_stop_in_another_session_wins_before_relation_write(pair, stream, station, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from generic_agents import fire_camera_pairs as camera

    duty, _, path, older, newer, _, _ = pair
    url = path+newer+'/camera-pairs/'+older
    body = command(_ok(duty.get(url)))
    ready, resume = threading.Event(), threading.Event()
    lock = camera._lock_source

    def wait_at_authority(*args):
        ready.set()
        assert resume.wait(timeout=12)
        lock(*args)

    monkeypatch.setattr(camera,'_lock_source',wait_at_authority)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(duty.post,url,json=body)
        try:
            assert ready.wait(timeout=6)
            _ok(station[3]('stop'))
        finally:
            resume.set()
        assert pending.result(timeout=8).status_code == 409
    engine().dispose()
    assert not _ok(duty.get(url))['items']
    assert not _ok(duty.get(path+newer))['incident_evidence'].get('camera_pairs')
    with Session(engine()) as db:
        assert not db.scalar(select(Audit.id).filter_by(workspace_id=stream[0],
                             action='industry.camera.compared'))


def test_compare_adjacent_only_and_serialize_conflicting_writes(pair, stream):
    from concurrent.futures import ThreadPoolExecutor
    duty, _, path, oldest, middle, _, _ = pair
    wid, observe = stream
    last = observe(70,box=(.18,.1,.29,.25))
    newest = alarms(wid)[last]
    assert len({oldest,middle,newest}) == 3
    adjacent = _ok(duty.get(path+middle))['incident_evidence']['camera_pairs']
    assert [v['peer'] for v in adjacent] == [oldest,newest]
    assert duty.get(path+oldest+'/camera-pairs/'+newest).status_code == 404
    start = path+middle+'/camera-pairs/'+newest
    reverse = path+newest+'/camera-pairs/'+middle
    version = _ok(duty.get(start))
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(duty.post,url,json=command(version,value))
                    for url,value in [(start,'same'),(reverse,'different')]]
        assert sorted(p.result(timeout=10).status_code for p in requests) == [200,409]
    engine().dispose()
    with Session(engine()) as db:
        confirmed, = db.scalars(select(Audit).filter_by(workspace_id=wid,
                             action='industry.camera.compared')).all()
        assert confirmed.data['previous'] == middle and confirmed.object_id == newest
    assert _ok(duty.get(start)) == _ok(duty.get(reverse))
