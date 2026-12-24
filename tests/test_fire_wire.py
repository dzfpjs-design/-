"""No network. Decisions and scoring use two different frozen sets of inputs."""
from datetime import datetime,timezone
from fractions import Fraction
from pathlib import Path
import json
import os
import pytest

from scripts.fire_wire_compare import assess,candidate,offsets,schedules
from scripts.fire_wire_neighbors import previous,confirms,replay,phases
from scripts.fire_wire_live import decide
from scripts.fire_wire_probe import exposure
from tests.fire_wire_trace import match
from scripts.fire_alert_video import checked


def prediction(frame,p):
    return dict(frame=frame,jpeg=str(frame),pts=frame,primary=p,box=[.18,.13,.28,.43],
                secondary=.01,secondary_box=None)


def test_relative_exposures_require_matching_timestamps():
    exposure(1,100,0,Fraction(1,1000),[4,5],Fraction(1,10))
    for stamp in (None,0,102):
        with pytest.raises(ValueError):
            exposure(1,stamp,0,Fraction(1,1000),[4,5],Fraction(1,10))
    assert list(offsets([0,1,2,3,4,5,6],'.1'))==[[0,3,6],[1,4],[2,5]]
    assert list(offsets([0,2,3,7,10],'.1'))==[[0,2,3,4],[1,3,4]]
    with pytest.raises(ValueError):
        list(offsets([0,1,1],'.1'))


def test_no_additional_calls_in_batches_with_a_primary_alarm():
    rows=[prediction(i,p) for i,p in enumerate([.5,.46,.33])]
    assert not previous(rows,[0,1,2],{1,2},'.1',one=False)
    assert candidate(rows) is None
    assert candidate(rows[1:])[0]==1
    assert previous(rows,[1,2],{1,2},'.1',one=True)==[1]
    assert previous(rows,[1,2],{1,2},'.3',one=True)==[]
    assert previous(rows,[1,2],{2},'.1',one=True)==[]
    assert confirms(rows,1)
    assert not confirms(rows,0)
    rows[0]['box']=[.7,.7,.9,.8]
    assert not confirms(rows,1)


def test_every_exposure_belongs_to_one_group_per_schedule():
    clock=list(range(83))
    rows=[prediction(i,.3) for i in clock]
    models=list(schedules(rows,clock,'.1'))
    assert len(models)==15
    for _,_,selected,groups,calls in models:
        assert [i for group in groups for i in group]==selected
        assert all(1<=len(group)<=5 for group in groups)
        assert len(calls)==len(groups)
    scores=assess(rows,clock,'.1',{i:prediction(i,.6) for i in clock})
    assert all(r['review']==r['calls'] and r['hits']==0 for r in scores)
    assert not candidate([dict(rows[0],primary=.05,secondary=.9,secondary_box=[0,0,1,1])])


def test_missing_or_discontinuous_packets_never_borrow_the_prior_frame():
    from generic_agents.fire_media_clock import UNKNOWN
    rows=[prediction(i,p) for i,p in enumerate([.25,.12,.6,.42])]
    left=dict(frame=0,jpeg='0',ordinal=1,pts=0,alarm=False)
    right=dict(frame=3,jpeg='3',ordinal=4,pts=300000,alarm=False)
    inputs=lambda frame:[dict(frames=[left,frame])]
    assert replay(rows,'.1',inputs(right))['pairs']==[(2,3)]
    for bad in [dict(right,pts=UNKNOWN),dict(right,ordinal=1),dict(right,pts=900000)]:
        assert replay(rows,'.1',inputs(bad))['pairs']==[]
    assert replay(rows,'.1',[dict(frames=[left]),dict(frames=[right])])['pairs']==[]


def test_continuous_clock_can_recover_a_neighbor_on_a_batch_boundary():
    rows=[prediction(i,p) for i,p in enumerate([.1,.2,.6,.45,.2,.1])]
    original=phases(rows,'.1')
    continuous=phases(rows,'.1',continuous=True)
    assert original['main']==continuous['main']
    assert original['all_gain']==4 and continuous['all_gain']==5


def test_dispatch_does_not_see_recorded_future_frames():
    stamp=datetime.now(timezone.utc)
    calls=[]
    def analyze(frames,context,pins):
        calls.append([x[1] for x in frames])
        return [dict(smoke_probability=p,alarm=p>=.5,box=[.1,.2,.3,.4],secondary_score=.2)
                for _,raw in frames for p in [float(raw)]]
    batch=[(stamp,b'.4',b'.6',200000,100000,1.),(stamp,b'.2',b'.9',500000,400000,1.3)]
    rows=decide(batch,analyze,{},[])['frames']
    assert calls==[[b'.4',b'.2'],[b'.6']]
    assert rows[0]['confirmed'] and not rows[0]['alarm']
    assert 'previous' not in rows[1]
    calls.clear()
    decide([*batch,(stamp,b'.5',b'.8',700000,600000,1.6)],analyze,{},[])
    assert calls==[[b'.4',b'.2',b'.5']]


def test_worker_trace_detects_any_dropped_primary_alarm():
    index={'a':prediction(1,.6),'b':prediction(3,.45)}
    batch=dict(selected='one',frames=[dict(at='one',jpeg='a',p=.6,s=.01,alarm=True),
                                      dict(at='two',jpeg='b',p=.45,s=.01,alarm=False)])
    assert match(batch,index)['frame']==1
    with pytest.raises(AssertionError):
        match(dict(batch,selected='two'),index)
    with pytest.raises(AssertionError):
        match(batch,dict(index,a=prediction(1,.3)))


@pytest.mark.skipif(not os.getenv('GA_FIRE_WIRE_ARCHIVE'),reason='Needs sealed local relay archive')
def test_compare_all_22_clips_and_34k_exposures():
    from scripts.fire_wire_probe import source
    from scripts.fire_wire_neighbors import phases as neighbor_phases
    root=Path(os.environ['GA_FIRE_WIRE_ARCHIVE']).resolve()
    report=json.loads(checked(root/'measured-7f3ae3e35b5b.json',
        '3e225dbbaa3ae626061e8a76d1059619542541cf5913940ffce111d8cc184b1a'))
    plan=json.loads(checked(root/'compare-34fc79aedf08.json',report['plan']))
    result=json.loads(checked(root/'neighbor-span.json',
        '3f574e0aecd595e73c04cbff58a0095a205c259c6be4c0883f4592cdbd2b90a0'))
    assert result['inputs']==plan['inputs']
    assert len(plan['inputs'])==len(report['results'])==44
    total=0
    for key,digest in plan['inputs'].items():
        name,variant=key.split('/')
        assert variant in ('source','relay')
        entry,_,clock=source(root.parent/'FIRESENSE',name)
        records=json.loads(checked(root/key/'result.json',digest))
        assert entry['sha256']==records['key']
        rows=records['rows']
        saved=json.loads(checked(root/key/'measured.json',report['results'][key]))
        extra=json.loads(checked(root/key/'second.json',saved['extra']))
        for i,v in enumerate(rows):
            assert v['frame']==i and v['pts']==clock[i]
            checked(root/key/f'{i:06}.jpg',v['jpeg'])
        assert all(rows[v['frame']]['jpeg']==v['jpeg'] for v in extra)
        total+=len(rows)
        assert len(rows)==len(clock)==saved['frames']
        assert saved['rates']==assess(rows,clock,entry['time_base'],{v['frame']:v for v in extra})
        assert neighbor_phases(rows,entry['time_base'],continuous=True)==result['clips'][key]['continuous']
    assert total==34304


def test_paired_trace_never_borrows_a_trigger_across_a_read_or_camera():
    anchor = dict(ordinal=101,pts=4000000,jpeg='a',p=.44,s=.01,alarm=False,
                  stable=True,changed=False,failed=False)
    before = dict(channel='north',receipt='first',sequence=3,frames=[anchor])
    hint = dict(side='start',trigger_ordinal=101,trigger_pts_us=4000000,
                trigger_sha='a',trigger_probability=.44)
    found = dict(ordinal=102,pts=4100000,jpeg='b',p=.6,s=.01,alarm=True,at='photo',adjacent=hint)
    batch = dict(channel='north',receipt='first',sequence=4,frames=[found],selected='photo')
    index = dict(b=dict(frame=7,primary=.6,secondary=.01))
    assert match(batch,index,before)['frame']==7
    for override in (dict(receipt='second'),dict(channel='south'),dict(sequence=2),
                     dict(frames=[dict(anchor,stable=False)])):
        with pytest.raises(AssertionError):
            match(batch,index,dict(before,**override))
