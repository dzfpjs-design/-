"""Publish independent burst alarms in capture order while keeping the best preview."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import evidence, industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_notice import pending_job
from generic_agents.industry_worker import process_workspace
from generic_agents.models import Audit, Job, now
from generic_agents.worker import process_once
from tests.test_fire_batch_locations import _original
from tests.test_fire_continuity import alarms
from tests.test_fire_mixed_alarms import _alarm
from tests.test_fire_review import _media
from tests.test_fire_wide_position import SMALL_LEFT, SMALL_RIGHT
from tests.test_industry_video import process, station  # noqa: F401


@pytest.mark.parametrize("case", ["natural", "reversed", "damaged"])
def test_stronger_later_alarm_does_not_reverse_the_queue(client, station, monkeypatch, case):  # noqa: F811
    wid, url, current, _, _ = station
    monkeypatch.setattr(video, "capture", lambda *args: [(now(), _media(i)) for i in (1, 2)])
    monkeypatch.setattr(video, "infer", lambda *args: [_alarm(SMALL_LEFT, .79), _alarm(SMALL_RIGHT, .98)])
    original = evidence.save_evidence
    attempts = []

    def save(db, p, image, *args):
        if image == _media(1):
            attempts.append(1)
            if case == "damaged":
                raise OSError("First original unavailable")
            if case == "natural" and len(attempts) == 1:
                raise TimeoutError("Retry this original")
        return original(db, p, image, *args)

    monkeypatch.setattr(evidence, "save_evidence", save)
    assert video.watch_once(wid)
    assert len(attempts) == (2 if case == "natural" else 1)
    strong = current()["latest"]["signal"]
    with Session(engine()) as db:
        jobs = {j.data["observation_id"]: j.id for j in db.scalars(select(Job).filter_by(
            workspace_id=wid, kind="process_observation", status="queued"))}
    assert strong in jobs
    if case == "damaged":
        assert list(jobs) == [strong]
        process(wid)
    else:
        weak, = jobs.keys() - {strong}
        assert pending_job(wid) == jobs[weak]
        if case == "reversed":
            assert process_once(job_id=jobs[strong], workspace_id=wid, kinds=["process_observation"], deliver=False)
            process_workspace(wid)
        else:
            process(wid)
        assert set(alarms(wid)) == {strong if case == "reversed" else weak}
        process(wid)

    engine().dispose()
    tasks = alarms(wid)
    assert tasks.keys() == jobs.keys() and len(set(tasks.values())) == len(jobs)
    assert _original(client, url, tasks[strong], strong) == _media(2)
    if case != "damaged":
        assert _original(client, url, tasks[weak], weak) == _media(1)
        second = weak if case == "reversed" else strong
        with Session(engine()) as db:
            row, = db.scalars(select(Audit).filter_by(workspace_id=wid,
                action="industry.alert.created", object_id=tasks[second]))
            assert row.data["association"] == ("earlier_region" if case == "reversed" else "different_region")
    assert not pending_job(wid)
