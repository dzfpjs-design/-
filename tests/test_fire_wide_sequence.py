"""The review shortcut belongs to an existing photo, never an alarm or a position."""
from datetime import timedelta
from time import sleep

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as worker
from generic_agents.db import engine
from generic_agents.fire_media_clock import Capture
from generic_agents.fire_review import FireFrame
from generic_agents.fire_wide_sequence import context, highlight
from generic_agents.models import now, Observation
from tests.test_fire_continuous_watch import start
from tests.test_fire_learning import _frame
from tests.test_fire_parallel_review import fail
from tests.test_fire_review import _endpoint, _media
from tests.test_industry_video import process, station  # noqa: F401
from tests.test_setup_trial import _ok


def burst():
    batch = Capture()
    base = now()
    results = []
    box = [.2,.03,.9,.86]
    for i,p in enumerate((.41,.36,.39)):
        stamp = base + timedelta(milliseconds=i*250)
        batch.append((stamp,_media(i+1)))
        batch.media.append((i*250000,1+i*8))
        batch.deliveries.append(stamp)
        results.append(_frame(alarm=False,visibility='detail',category='weak',reason='疑点待核',
                              smoke_probability=p,secondary_score=.63,box=box,secondary_box=box))
    return batch, results


@pytest.mark.parametrize('fault',[
    dict(smoke_probability=.5), dict(smoke_probability=.25), dict(secondary_score=.49),
    dict(secondary_box=[0,.1,.45,.6]),dict(box=None),dict(smoke_probability=None),
    dict(view_check='transition'),dict(view_check='unconfirmed'),dict(signal_missing=True),
    dict(observation_issue='frozen'),dict(exposure_issue='dark'),dict(visibility='limited'),
    dict(view_changed=True),dict(comparison_failed=True),dict(learned=True),
    dict(follow_up=True),dict(temporal_review={'area':[]}),dict(alarm=True),
])
def test_require_independent_good_images(fault):
    batch, rows = burst()
    assert context(batch,rows,0) == dict(count=3,interval_ms=500)
    assert context(batch,rows,1) is None
    rows[1].update(fault)
    assert context(batch,rows,0) is None


@pytest.mark.parametrize('fault',['cut','duplicate','unknown','ordinal','lag','clock','missing','backwards'])
def test_broken_clock_or_repeated_image_never_gets_priority(fault):
    batch, rows = burst()
    if fault == 'cut':
        batch.cuts = {2}
    if fault == 'duplicate':
        batch[2] = batch[2][0],batch[0][1]
    if fault == 'unknown':
        batch.media[0] = None,1
    if fault == 'ordinal':
        batch.media[1] = 250000,1
    if fault == 'lag':
        batch.deliveries[-1] += timedelta(seconds=1)
    if fault == 'clock':
        batch.media[-1] = 900000,17
    if fault == 'missing':
        batch.deliveries = []
    if fault == 'backwards':
        batch.media[-1] = 200000,17
    assert context(batch,rows,0) is None


def test_no_distracting_shortcut_when_other_available_images_disagree():
    frames,rows = burst()
    assert highlight(frames,rows,0)
    rows[1]['smoke_probability'] = .08
    rows[2]['secondary_score'] = .05
    assert not highlight(frames,rows,0)
    assert highlight(frames[:1],rows[:1],0)
    rows[2]['secondary_score'] = .75
    frames[2] = frames[2][0], frames[0][1]
    assert not highlight(frames,rows,0)


def test_variable_clock_join_never_borrows_from_an_earlier_start():
    from fractions import Fraction
    from scripts.fire_join_opportunities import evaluate
    _,rows = burst()
    source = [dict(jpeg=str(i),pts=t,primary=.4 if i==0 else .35,secondary=.6,
                   box=rows[0]['box'],secondary_box=rows[0]['box'])
              for i,t in enumerate([0, 3, 25, 51, 79, 104, 129, 154])]
    data = evaluate(source,Fraction(1,100))
    assert data['starts']==[0]
    assert data['counts']['backed']==data['counts']['sequence_without_primary']==1
    assert data['counts']['joins']==4 and data['counts']['short']==4
    assert not evaluate(source[1:],Fraction(1,100))['starts']


def test_only_current_unmodified_camera_hints_get_a_shortcut(client,station,monkeypatch):  # noqa: F811
    from generic_agents.fire_hints import wide_positions
    from generic_agents.industry_observation import IndustryObservationGrant
    from generic_agents.industry_video import IndustryVideoWatch

    wid,current,stop = start(client,station)
    path = _endpoint(station[1],current)
    rows = burst()[1]
    frames = None
    def read(gateway,channel,deadline,permit,submit):
        nonlocal frames
        frames,_ = burst()
        sleep(.55)
        permit()
        submit(frames)
    monkeypatch.setattr(worker,'read_segment',read)
    monkeypatch.setattr(worker,'infer',lambda *args:rows)
    monkeypatch.setattr(worker,'_blocked',fail)
    assert worker.watch_once(wid)
    assert 'wide_hint' not in current()
    process(wid)
    engine().dispose()
    item, = _ok(client.get(path+'?view=hints'))['frames']
    assert current()['wide_hint'] == dict(id=item['id'],position=0,at=item['at'],count=3)
    photo = path+'/hint/'+item['id']
    assert client.get(photo).content == frames[0][1]
    assert current.staff.get(photo).status_code == 403
    assert _ok(client.get(station[1]+'/alerts'))['total']==0
    with Session(engine()) as db, db.begin():
        f = db.get(FireFrame,item['id'])
        w = db.scalars(select(IndustryVideoWatch).filter_by(workspace_id=wid)).one()
        grant = db.get(IndustryObservationGrant,w.grant_id)
        active = {f.scope:(w,grant)}
        assert wide_positions(db,wid,active,now())[f.scope]['id']==f.id
        assert not wide_positions(db,wid,active,f.observed+timedelta(hours=25))
        obs = db.get(Observation,f.signal)
        signal,entity = f.signal,obs.entity_id
        assert entity
        obs.entity_id = None
    assert not current().get('wide_hint')
    assert not _ok(client.get(path+'?view=hints'))['frames']
    with Session(engine()) as db, db.begin():
        db.get(Observation,signal).entity_id = entity
    assert current()['wide_hint']['id']==item['id']
    with Session(engine()) as db, db.begin():
        f = db.scalars(select(FireFrame).filter_by(workspace_id=wid)).one()
        data = f.data
        f.data = {**data,'viewing':{**data['viewing'],'wide_hint':dict(count=4,interval_ms=650)}}
    assert not current().get('wide_hint')
    assert client.get(photo).status_code == 409
    with Session(engine()) as db, db.begin():
        db.get(FireFrame,item['id']).data = data
    assert current()['wide_hint']['id']==item['id']
    _ok(stop('stop'))
    assert not current().get('wide_hint')
