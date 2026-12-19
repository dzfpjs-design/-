"""Historical camera days for release tests. Images and detector scores are controlled."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from generic_agents import industry_camera_reports, industry_video_worker as worker
from generic_agents.agents import perception_agent
from generic_agents.contracts import digest
from generic_agents.fire_review import FireFrame
from generic_agents.industry_observation import _reading
from generic_agents.industry_video import IndustryVideoWatch, consent_matches, permission
from generic_agents.models import MediaChannel, MediaGateway, Observation, VideoReadReservation
from generic_agents.observation_inputs import job_for
from generic_agents.services import audit
from generic_agents.video_read_boundary import CHINA, checked
from generic_agents.workspace_observation_intake import guard_execution


def _historical_ticket(db, p, app, watch, grant, reserved):
    # reserve() accounts for reads at the live database clock. These historical
    # days precede the station's first read, each with its own empty daily ledger.
    channel = db.get(MediaChannel, watch.channel_id)
    gateway = db.get(MediaGateway, channel.gateway_id)
    proof = permission(db, p, app, grant, channel, gateway)
    assert consent_matches(watch, grant, proof)
    lease = str(uuid4())
    key = 'watch:' + lease
    request = dict(channel_id=channel.id, actor_id=p.user_id, workspace_id=p.workspace_id,
                   request_key=key, mode='automatic', seconds=worker._duration(db, watch),
                   kind='clip', controller_id=None, controller_generation=None)
    usage = dict(business_day=reserved.astimezone(CHINA).date().isoformat(), used=0,
                 watch_active=False, last_read_at=None, legacy_units=0)
    receipt = dict(request=request, authority=proof, reserved_at=reserved.isoformat(), usage_before=usage)
    ticket = VideoReadReservation(workspace_id=p.workspace_id, channel_id=channel.id,
        actor_id=p.user_id, source_key=proof['source_key'], request_key=key, created_at=reserved,
        data=dict(receipt=receipt, receipt_hash=digest(receipt)))
    db.add(ticket)
    db.flush()
    audit(db, p, 'media.read_budget.reserved', ticket.id, {'kind': 'clip', 'mode': 'automatic'})
    return lease, checked(ticket).id


def historical_frame(parent, p, app, row, grant, task, stamp, jpeg, scores):
    """Produce a requested, below-threshold photo and its actual processing events."""
    reserved = stamp - timedelta(seconds=1)
    received = stamp + timedelta(milliseconds=100)
    grant.enabled_at = min(grant.enabled_at, reserved)
    parent.flush()
    # The perception gateway commits its invocation reservation before execution.
    # Keep those commits inside the caller's fixture transaction via savepoints.
    with Session(parent.connection(), join_transaction_mode='create_savepoint', expire_on_commit=False) as db:
        @event.listens_for(db, 'before_flush')
        def capture_clock(session, *_):
            for item in session.new:
                if hasattr(item, 'created_at') and item.created_at is None:
                    item.created_at = received

        lease, ticket_id = _historical_ticket(db, p, app, row, grant, reserved)
        # Use a snapshot so a past request cannot displace today's watch or its alarm.
        watch = IndustryVideoWatch(id=row.id, workspace_id=row.workspace_id, grant_id=row.grant_id,
            actor_id=row.actor_id, channel_id=row.channel_id, version=row.version, enabled=row.enabled,
            data={**row.data, 'lease': lease, 'receipt': ticket_id, 'requested': True})
        result = dict(scores, category='weak', reason='复查', alarm=False)
        continuous = watch.data.get('continuous')
        if continuous:
            result['media_clock'] = dict(pts_us=0, ordinal=0)
        with patch.object(industry_camera_reports, 'now', return_value=received):
            worker._post(db, p, watch, grant, app, [(stamp, jpeg)], [result], None,
                         sequence=1 if continuous else None)
        db.flush()
        signal = watch.data['latest']['signal']
        frame = db.scalars(select(FireFrame).filter_by(signal=signal)).one()
        # Independent archived cases supply group membership, never the photo label.
        assert frame.task_id is None and frame.label is None
        frame.task_id = task.id
        obs = db.get(Observation, signal)
        job = job_for(db, p, obs)
        job.attempts = 1
        job.status = 'running'
        guard_execution(db, p, job, obs, first=True)
        outcome = perception_agent(db, p, obs, job.data['extractor_id'], job.attempts)
        assert outcome['status'] == 'processed'
        guard_execution(db, p, job, obs)
        audit(db, p, 'perception.process', signal, {'status': obs.status})
        job.status = 'succeeded'
        db.flush()
        reading = _reading(db, p, grant, obs, checking=True)
        assert reading and reading['startup_mode'] == 'automatic' and reading['metric_ok']
        db.commit()
        return frame.id
