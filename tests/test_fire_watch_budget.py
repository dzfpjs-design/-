"""Business-day accounting and physical-source contention across transports."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from generic_agents import audio_stream_budget as audio, video_read_boundary as budget
from generic_agents.db import engine
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import MediaChannel, MediaGateway, VideoReadReservation, now
from generic_agents.security import Principal
from tests.test_industry_video import station
from tests.test_video_read_boundary import actor, configured, media_runtime, mocked_runtime


def test_yesterday_does_not_exhaust_today_but_cooldown_crosses_midnight(client, media_runtime):
    _,_,_,ch,_ = configured(client, type_rule={'cooldownEnabled': True, 'cooldown': 15})
    with Session(engine()) as db:
        channel = db.get(MediaChannel, ch['id'])
        gateway = db.get(MediaGateway, channel.gateway_id)
        p = actor(db,channel)
        midnight = now().astimezone(budget.CHINA).replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(days=3)
        key = budget.physical(db,channel,gateway)[0]
        def record(i):
            stamp = midnight-timedelta(minutes=4,seconds=i)
            request = dict(mode='automatic',kind='clip',seconds=1,channel_id=channel.id,
                           workspace_id=p.workspace_id,actor_id=p.user_id,request_key='prior-'+str(i))
            receipt = dict(request=request,reserved_at=stamp.isoformat(),authority={'source_key':key})
            return dict(workspace_id=p.workspace_id,actor_id=p.user_id,channel_id=channel.id,
                        source_key=key,created_at=stamp,request_key=request['request_key'],
                        data=dict(receipt=receipt,receipt_hash=budget.digest(receipt)))
        for i in range(0,10000,500):
            db.execute(insert(VideoReadReservation),[record(n) for n in range(i,i+500)])
        # A 10,001st record from another day used to block every later attempt.
        db.execute(insert(VideoReadReservation),[record(86401)])
        with pytest.raises(budget.ReadBudgetWait,match='间隔') as wait:
            budget.available(db,p,channel,gateway,'manual',4,midnight)
        assert wait.value.retry_at == midnight+timedelta(minutes=11)
        _,state=budget.available(db,p,channel,gateway,'manual',4,wait.value.retry_at)
        assert state['used']==0


def test_only_active_watch_excludes_video_and_audio_reservations(station):
    wid,*_=station
    with Session(engine()) as db:
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        channel=db.get(MediaChannel,row.channel_id)
        gateway=db.get(MediaGateway,channel.gateway_id)
        p=Principal(row.actor_id,wid,'admin','boundary-test')
        row.data={**row.data,'lease':str(uuid4()),'stream_until':None}
        budget.available(db,p,channel,gateway,'manual',4,now())
        until=now()+timedelta(seconds=55)
        row.data={**row.data,'stream_until':until.timestamp()}
        with pytest.raises(budget.ReadBudgetWait,match='值守'):
            budget.reserve(db,p,channel,gateway,'manual',4,str(uuid4()))
        definition={'binding':{'binding_hash':'a'*64,'read_bounds':dict(
            daily_limit=10,cooldown_minutes=0,max_read_seconds=60)}}
        stream=SimpleNamespace(id=str(uuid4()),workspace_id=wid,actor_id=p.user_id,
            channel_id=channel.id,status='queued',data=dict(generation=1,definition=definition,
            definition_hash=budget.digest(definition),read_reservations=[]))
        with pytest.raises(budget.ReadBudgetWait,match='值守'):
            audio.reserve(db,p,stream,channel,gateway,10,'audio',1)
        assert not stream.data['read_reservations']
        budget.available(db,p,channel,gateway,'manual',4,until)
