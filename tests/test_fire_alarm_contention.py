"""An accepted camera alarm must not sleep through a burst of authorization checks."""
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_worker as alerts, industry_video_worker as video
from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_observation import IndustryObservationGrant
from generic_agents.models import DomainInstance
from generic_agents.worker import process_once
from tests.test_industry_video import station
from tests.test_setup_trial import _ok


def test_busy_smoke_application_retries_after_commit(client,station,monkeypatch):
    wid,url,current,_,_ = station
    assert video.watch_once(wid)
    signal = current()['frame']['signal']
    assert process_once(workspace_id=wid,kinds=['process_observation'],deliver=False)
    monkeypatch.setattr(video,'kick',lambda *a,**kw:())
    with Session(engine()) as db, db.begin():
        # Another camera is still checking the same application. The worker
        # must not create a task until it can recheck the current release.
        db.get(DomainInstance,url.rsplit('/',1)[1],with_for_update=True)
        started = time.monotonic()
        busy = alerts.cycle(wid)
        duration = time.monotonic()-started
        assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
    print('busy while smoke application locked',busy,'scheduler tick',round(duration,3))
    assert duration < 2
    assert busy
    assert alerts.cycle(wid)
    engine().dispose()
    assert _ok(client.get(url+'/alerts'))['total']==1
    with Session(engine()) as db:
        assert db.scalars(select(IndustryAlarm.signal_id).filter_by(workspace_id=wid)).all()==[signal]


def test_poll_hint_cannot_survive_withdrawal_of_camera_grant(client,station,monkeypatch):
    wid,url,current,_,_ = station
    assert video.watch_once(wid)
    assert process_once(workspace_id=wid,kinds=['process_observation'],deliver=False)
    grant_id = current()['grant_id']
    app = url.rsplit('/',1)[1]
    monkeypatch.setattr(video,'kick',lambda *a,**kw:())
    with Session(engine()) as db, db.begin():
        db.get(DomainInstance,app,with_for_update=True)
        db.get(IndustryObservationGrant,grant_id).bound = False
        db.flush()
        assert alerts.cycle(wid)
    with Session(engine()) as db, db.begin():
        db.get(DomainInstance,app,with_for_update=True)
        assert not alerts.cycle(wid)
    assert not alerts.cycle(wid)
    assert _ok(client.get(url+'/alerts'))['total']==0
    with Session(engine()) as db:
        assert not db.scalar(select(IndustryAlarm.id).filter_by(workspace_id=wid))
