"""Evidence lifecycle for continuous weak smoke. Requires the disposable test database."""
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
from time import sleep

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_segment as segment, industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_video import IndustryVideoWatch
from tests.test_fire_continuous_watch import start, picture
from tests.test_fire_learning import _frame
from tests.test_fire_review import _change, _endpoint
from tests.test_industry_video import station, process
from tests.test_setup_trial import _ok


def test_more_useful_hint_survives_throttle_reload_and_stop(client, station, monkeypatch):
    from generic_agents.fire_media_clock import Capture
    wid,current,change=start(client,station)
    path=_endpoint(station[1],current)
    first=[]
    second=picture('blue')[0][1]
    area=[.4,.1,.5,.2]
    seen=[]
    def timed(items):
        frames=Capture()
        frames.extend(items)
        frames.media=[(round((t-first[0]).total_seconds()*1000000),
                       1+round((t-first[0]).total_seconds()*10)) for t,_ in frames]
        return frames
    def stream(g,c,d,validate,submit):
        first.extend(picture('red')[0])
        submit(timed([tuple(first)]))
        card = current()
        prefix = station[1]+'/video-watch/'+card['grant_id']+'/frame/'
        old = prefix+card['frame']['signal']
        assert client.get(old).content==first[1]
        sleep(2.05)  # Exercise the ordinary observation clock and future-frame rejection.
        submit(timed([(first[0]+timedelta(seconds=2),second),
                (first[0]+timedelta(seconds=2.3),picture('black')[0][1])]))
        card = current()
        assert card['frame']['signal']==card['latest']['signal']
        link = prefix+card['frame']['signal']
        assert client.get(link).content==second and current.staff.get(link).status_code==403
        assert client.get(old).status_code in (403,404,409)
        submit(timed([(first[0]+timedelta(seconds=3),picture('orange')[0][1])]))
        assert client.get(link).content==second
    def infer(batch,context,*args):
        window=context['_segment']
        seen.append((window['segment'],window['batch']))
        results=[dict(_frame(),alarm=False,category='weak',visibility='detail',
                      reason='单帧疑点',smoke_probability=.25+.15*i) for i in range(len(batch))]
        if window['batch']>1:
            results[0]['temporal_review']=dict(earlier=first[0].isoformat(),prior_sha=sha256(first[1]).hexdigest(),
                                               box=area,kind='secondary')
        return results
    monkeypatch.setattr(video,'read_segment',stream)
    def fail(p, identity, lease, stage, exc):
        raise exc
    monkeypatch.setattr(video,'_blocked',fail)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert seen==[(seen[0][0],i) for i in (1,2,3)]
    assert not current()['issue']
    for _ in range(2):
        process(wid)
    engine().dispose()
    data=_ok(client.get(path+'?view=hints'))
    assert data['hints']==2 and _ok(client.get(station[1]+'/alerts'))['total']==0
    item,older=data['frames']
    assert item['earlier']==first[0].isoformat() and item['area']==area and 'earlier' not in older
    assert item['interval_ms']==2000
    assert 'prior_sha' not in item and 'temporal' not in item
    image=path+'/hint/'+item['id']
    assert client.get(image).content==second and current.staff.get(image).status_code==403
    _change(client,path,'hint_label',frame_id=item['id'],label='uncertain')
    engine().dispose()
    saved,=_ok(client.get(path+'?view=examined'))['frames']
    assert saved['label']=='uncertain' and saved['area']==area
    with Session(engine()) as db:
        row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
        assert row.data['sent']['at']==first[0].isoformat()
        assert '_segment' not in row.data and 'history' not in row.data
        frame=db.get(FireFrame,item['id'])
        assert set(frame.data['temporal'])=={'box','kind','earlier','prior_sha','media_interval_us'}
        assert row.data['capture']['samples']==4 and row.data['capture']['max_media_ms']==2000
    _ok(change('stop'))
    assert client.get(image).status_code in (403,404,409)


def test_an_alarm_wins_even_when_it_is_not_the_matched_frame():
    frame=dict(category='weak',alarm=False,follow_up=False,smoke_probability=.45,
               visibility='detail',temporal_review={'box':[0,0,.1,.1],'media_interval_us':2200000})
    alarm=dict(category='alert',alarm=True,follow_up=True,smoke_probability=.51)
    batch=picture('orange')+picture('blue')
    assert video._select_frame(None,None,batch,[frame,alarm],False)==1
    other={**frame,'temporal_review':None,'smoke_probability':.48}
    assert video._select_frame(None,None,batch,[frame,other],False)==0
    assert video._select_frame(None,None,batch,[{**frame,'learned':True},{**other,'learned':True}],False)==0
    assert video._select_frame(None,None,batch,[frame,{**other,'learned':True}],False)==0
    assert video._select_frame(None,None,batch,[{**frame,'visibility':'limited'},other],False)==1


@pytest.mark.parametrize('failed',[False,True])
def test_silent_feed_drains_read_frames_but_never_bridges_a_failed_commit(monkeypatch,failed):
    import generic_agents.instance_live_video as live
    proc=SimpleNamespace(stdout=object(),stopped=False,poll=lambda:None)
    proc.kill=lambda:setattr(proc,'stopped',True)
    frames=list(range(12 if failed else 3))
    clock=[0]
    def available(*args):
        if not frames:
            clock[0]+=1
        return ([proc.stdout] if frames else [],[],[])
    monkeypatch.setattr(segment,'select',SimpleNamespace(select=available))
    monkeypatch.setattr(segment,'time',SimpleNamespace(monotonic=lambda:clock[0]))
    monkeypatch.setattr(live,'_read_frame',lambda *args:frames.pop(0))
    collected=[]
    def store(batch):
        collected.extend(r for _,r in batch)
        if failed:
            raise ValueError('save failed')
    with pytest.raises(ValueError if failed else TimeoutError,match='save failed' if failed else 'Silent camera'):
        segment.batches(proc,20,store)
    assert proc.stopped and collected==list(range(5 if failed else 3))

@pytest.mark.parametrize('end,allowed',[(2150000,True),(0,False),(1300000,False),(2900000,False),(-(1<<63),False)])
def test_pts_must_confirm_elapsed_time_and_never_veto_alarm(end,allowed):
    from generic_agents.fire_media_clock import Capture, Timeline
    t=Timeline()
    window={}
    start,image=picture('red')[0]
    for step,pts in enumerate((0,1100000,end)):
        batch=Capture()
        batch.append((start+timedelta(seconds=step),image if not step else picture('blue')[0][1]))
        batch.media.append((pts,step*10+1))
        t.before(batch,window)
        entry=dict(alarm=True) if step<2 else dict(alarm=False,temporal_review={
            'earlier':start.isoformat(),'prior_sha':sha256(image).hexdigest()})
        t.after(batch,[entry],window)
        if step<2:
            assert entry['alarm']
    assert bool(entry.get('temporal_review'))==allowed
    assert t.data['samples']==3 and t.data['decoded_through']==21
    assert t.data['withheld']==int(not allowed)
    if allowed:
        assert entry['temporal_review']['media_interval_us']==end


def test_new_alarm_in_mixed_batch_wins_over_last_location(client,station,monkeypatch):
    wid,current,_=start(client,station)
    def stream(g,c,d,validate,submit):
        submit(picture('red')+picture('white'))
        submit(picture('yellow')+picture('blue')+picture('black'))
    def infer(batch,context,*args):
        def detection(x,score):
            return dict(_frame(),alarm=True,follow_up=True,category='alert',smoke_probability=score,
                        follow_up_box=[x,.2,x+.1,.3],reason='疑似烟雾')
        clear=dict(_frame(),alarm=False,category='weak',reason='疑点')
        primary=detection(.2,.87)
        return [primary,clear] if len(batch)==2 else [primary,detection(.8,.6),clear]
    monkeypatch.setattr(video,'read_segment',stream)
    monkeypatch.setattr(video,'infer',infer)
    assert video.watch_once(wid)
    assert not current()['issue']
    for _ in range(2):
        process(wid)
    with Session(engine()) as db:
        photos=db.scalars(select(FireFrame).filter_by(workspace_id=wid)).all()
        assert {f.data['sha'] for f in photos}=={sha256(picture(c)[0][1]).hexdigest() for c in ('red','blue')}
    assert _ok(client.get(station[1]+'/alerts'))['total']==2
