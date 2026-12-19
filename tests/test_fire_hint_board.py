"""Exercise the fixed photo board against real watch, review and image endpoints."""
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from tests import test_fire_hints as captures
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint, _media
from tests.test_fire_sampling import _sample
from tests.test_industry_video import station
from tests.test_setup_trial import _ok


LOCAL = [.1,.2,.3,.4]
WIDE = [.1,.1,.8,.8]


@pytest.fixture
def board(client,station,monkeypatch):
    wid,url,current,change,_ = station
    review = _endpoint(url,current)
    endpoint = review+'/hints/board'
    images = {}

    def shoot(condition='local'):
        serial = len(images)+1
        # The existing watch fixture moves the last upload outside the reminder period.
        # Exercise real receipt creation, observation processing and photo persistence.
        area = WIDE if condition in ('limited','wide') else LOCAL
        features = dict(box=area,secondary_box=area)
        if condition!='legacy':
            features['visibility'] = 'limited' if condition=='limited' else 'detail'
        with monkeypatch.context() as capture:
            capture.setattr(captures,'_frame',lambda:_frame(**features))
            captures._shoot(wid,capture,serial)
        signal = current()['latest']['signal']
        with Session(engine()) as db:
            item, = db.scalars(select(FireFrame).filter_by(workspace_id=wid,signal=signal))
            images[item.id] = _media(serial)
            return item.id

    def read(**params):
        response = client.get(endpoint,params=params)
        data = _ok(response)
        assert 'no-store' in response.headers['cache-control']
        assert len(data['frames'])<=4
        for item in data['frames']:
            assert item['hint'] is True and item['subject']==data['subject']
            assert not set(item).intersection({'signal','sha','features','score','receipt'})
        return data

    def originals(page):
        for item in page['frames']:
            response = client.get(review+'/hint/'+item['id'])
            assert response.status_code==200 and 'no-store' in response.headers['cache-control']
            assert response.content==images[item['id']]

    return SimpleNamespace(shoot=shoot,read=read,review=review,url=endpoint,originals=originals,
                           current=current,change=change,staff=current.staff)


def _ids(page):
    return [item['id'] for item in page['frames']]


def test_walk_both_directions_without_duplicates_or_gaps(board):
    empty = board.read()
    assert not empty['frames'] and empty['hints']==empty['newer']==empty['older']==0
    ids = [board.shoot() for _ in range(10)][::-1]
    first = board.read()
    second = board.read(older=_ids(first)[-1])
    last = board.read(older=_ids(second)[-1])
    assert _ids(first)+_ids(second)+_ids(last)==ids
    stamps = []
    for page,newer,older in [(first,0,6),(second,4,2),(last,8,0)]:
        assert (page['newer'],page['older'],page['hints'])==(newer,older,10)
        assert all(item['label'] is None for item in page['frames'])
        stamps.extend(datetime.fromisoformat(item['at']) for item in page['frames'])
        board.originals(page)
    assert stamps==sorted(stamps,reverse=True)
    assert _ids(board.read(newer=ids[8]))==ids[4:8]
    assert _ids(board.read(newer=ids[4]))==ids[:4]
    assert _ids(board.read(newer=ids[2]))==ids[:2]
    anchored = board.read(anchor=ids[3])
    assert _ids(anchored)==ids[3:7] and (anchored['newer'],anchored['older'])==(3,3)
    assert _ids(board.read(anchor=ids[-1]))==ids[-1:]


def test_keep_original_slots_across_new_photo_label_retry_and_correction(client,board):
    ids = [board.shoot() for _ in range(6)][::-1]
    original = board.read()
    pinned = _ids(original)
    assert pinned==ids[:4]
    added = board.shoot()
    target = pinned[1]
    payload = dict(version=original['version'],action='hint_label',request_id=str(uuid4()),
                   frame_id=target,label='clear')
    _ok(client.post(board.review,json=payload))
    _ok(client.post(board.review,json=payload))
    assert client.post(board.review,json=dict(payload,request_id=str(uuid4()),frame_id=pinned[2])).status_code==409
    engine().dispose()
    fixed = board.read(keep=pinned)
    assert fixed['version']==original['version']+1
    assert _ids(fixed)==pinned and (fixed['newer'],fixed['older'],fixed['hints'])==(1,2,6)
    assert [r['label'] for r in fixed['frames']]==[None,'clear',None,None]
    assert 'condition' not in fixed['frames'][1]
    board.originals(fixed)
    assert _ids(board.read())==[added,pinned[0],pinned[2],pinned[3]]
    assert _ids(board.read(older=pinned[-1]))==ids[4:]
    assert _ids(board.read(newer=pinned[0]))==[added]
    assert client.get(board.url,params={'anchor':target}).status_code==409

    _change(client,board.review,'hint_label',frame_id=target,label='smoke',region=LOCAL)
    engine().dispose()
    corrected = board.read(keep=pinned)
    assert _ids(corrected)==pinned and corrected['hints']==6
    assert [r['label'] for r in corrected['frames']]==[None,'smoke',None,None]
    assert corrected['frames'][1]['region']==LOCAL
    board.originals(corrected)
    assert _ids(_ok(client.get(board.review+'?view=confirmed')))==[target]
    _change(client,board.review,'hint_label',frame_id=target,label='uncertain')
    engine().dispose()
    single = board.read(keep=[target])
    assert _ids(single)==[target] and single['frames'][0]['label']=='uncertain'
    assert 'region' not in single['frames'][0]
    assert _ids(board.read(keep=pinned))==pinned
    assert not _ok(client.get(board.review+'?view=confirmed'))['frames']
    assert board.current()['pending_hints']==6


def test_board_validates_scope_parameters_and_damaged_slot_without_replacement(client,board):
    ids = [board.shoot(c) for c in ('legacy','local','wide','limited')][::-1]
    original = board.read()
    assert [r.get('condition') for r in original['frames']]==['limited','wide','local',None]
    board.originals(original)
    assert board.staff.get(board.url).status_code==403
    image = board.review+'/hint/'+ids[0]
    assert board.staff.get(image).status_code==403
    unknown = str(uuid4())
    for params in (dict(anchor=ids[0],older=ids[1]),dict(older=ids[1],newer=ids[2]),
                   dict(keep=ids,anchor=ids[0]),dict(keep=ids[:2],newer=ids[0]),
                   dict(keep=[ids[0],ids[0]]),dict(keep=ids+[unknown]),dict(anchor='invalid'),
                   dict(keep=['invalid']),dict(anchor=ids[:2]),dict(newer=ids[:2]),dict(older=ids[:2])):
        assert client.get(board.url,params=params).status_code==422
    for params in (dict(keep=[ids[0],unknown]),dict(anchor=unknown),dict(newer=unknown),
                   dict(older=unknown),dict(newer=ids[0]),dict(older=ids[-1])):
        assert client.get(board.url,params=params).status_code==409

    with Session(engine()) as db,db.begin():
        frame = db.get(FireFrame,ids[0])
        before = frame.data
        frame.data = dict(before,viewing=dict(before['viewing'],visibility='detail'))
    damaged = board.read(keep=ids)
    assert _ids(damaged)==ids and damaged['frames'][0]['unavailable']
    assert 'condition' not in damaged['frames'][0]
    assert client.get(image).status_code==409
    with Session(engine()) as db,db.begin():
        db.get(FireFrame,ids[0]).data = before
    board.originals(board.read(keep=ids))
    _ok(board.change('stop'))
    engine().dispose()
    assert client.get(board.url,params={'keep':ids}).status_code==409
    assert client.get(image).status_code==409


def test_blind_capture_never_gets_a_condition_when_sampling_ends(client,board):
    _sample(client,board.review)
    sampled = board.shoot('local')
    assert board.read()['hints']==0
    assert client.get(board.url,params={'keep':[sampled]}).status_code==409
    pending = board.shoot('limited')
    for active in (True,False):
        if not active:
            _sample(client,board.review,False)
            engine().dispose()
        page = board.read()
        assert _ids(page)==[pending] and page['hints']==1
        assert 'condition' not in page['frames'][0] and 'review_cue' not in page['frames'][0]
        board.originals(page)
