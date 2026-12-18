"""Unobserved time never supplies a positive observation."""
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import os
import struct

import pytest
from fastapi import HTTPException

from generic_agents import fire_interval as gap
from generic_agents.fire_adjacent import CameraPipe
from generic_agents.fire_media_clock import Capture,Timeline,UNKNOWN

AT = datetime(2026,1,1,tzinfo=timezone.utc)


def row(p,**values):
    return dict(smoke_probability=p,alarm=p>=.5,box=[.1,.1,.5,.5]) | values


def group(initial=False):
    batch = Capture()
    n = 1 if initial else 10
    batch.extend([(AT,b'left'),(AT+timedelta(milliseconds=300),b'right')])
    batch.media=[(0,n),(300000,n+4)]
    batch.interval[n+4]=[(AT+timedelta(milliseconds=i*75),bytes([i]),75000*i,n+i) for i in range(1,4)]
    return batch,[row(.43 if initial else .36),row(.33)]


@pytest.mark.parametrize('initial',[True,False])
def test_checked_jpeg_retains_original_position_and_rechecks_both_samples(initial):
    batch,rows=group(initial)
    decision=gap.Review()
    plan=decision.plan(batch,rows,.5)
    assert len(plan[2])==(1 if initial else 3)
    assert decision.plan(batch,rows,.5) is None
    audits=[]
    def infer(pictures,context,pins,validate):
        audits.append(pictures)
        assert context['_check_pairs'] and pictures[0][0]<pictures[1][0]
        if initial:
            return [row(.43,pair_aligned=True),row(.58)]
        return [row(.52 if pictures[0][1]==b'\x02' else .28,pair_aligned=True),row(.33)]
    stats=gap.recover(plan,batch,rows,dict(threshold=.5),[],lambda:None,infer)
    assert stats['interval_confirmed']==1 and len(batch)==len(rows)==len(batch.media)==3
    assert batch[0][0]<batch[1][0]<batch[2][0]
    assert batch[1][1]==(b'\x01' if initial else b'\x02')
    primary=rows[1]
    assert primary['alarm'] and not rows[0]['alarm'] and not rows[-1]['alarm']
    assert primary['media_clock']['ordinal']==batch.media[1][1]
    anchor=primary['adjacent']
    assert anchor['side']==('start' if initial else 'end')
    assert anchor['trigger_sha']==sha256(b'left' if initial else b'right').hexdigest()
    assert len(audits)<=3


@pytest.mark.parametrize('problem', ['alarm','signal_missing','comparison_failed','view_changed',
                                      'other box','short','bad order','unknown','jump','different threshold'])
def test_do_not_infer_from_unusable_context(problem):
    batch,rows=group()
    if problem=='other box':
        rows[1]['box']=[.7,.7,.9,.9]
    elif problem=='unknown':
        batch.media[0]=(UNKNOWN,10)
    elif problem=='short':
        batch.interval.clear()
    elif problem=='jump':
        batch.media[1]=(2_000_001,14)
    elif problem=='bad order':
        batch.interval[14]=[(AT,b'bad',-5,13)]
    elif problem!='different threshold':
        rows[0][problem]=True
    assert gap.Review().plan(batch,rows,.7 if problem=='different threshold' else .5) is None


@pytest.mark.parametrize('bad', ['missing','low','unregistered','different view','unmatched','anchor','revoked'])
def test_no_evidence_from_unconfirmed_rescore(bad):
    batch,rows=group()
    plan=gap.Review().plan(batch,rows,.5)
    def infer(*_):
        candidate=row(.62, pair_aligned=True)
        if bad=='missing':
            candidate['signal_missing']=True
        if bad=='low':
            candidate['smoke_probability']=.48
        if bad=='unregistered':
            candidate['pair_aligned']=False
        if bad=='different view':
            candidate['view_changed']=True
        if bad=='unmatched':
            candidate['box']=[.72,.2,.85,.8]
        return [candidate,row(.33,comparison_failed=bad=='anchor')]
    permissions=iter((True,False))
    def validate():
        if bad=='revoked' and not next(permissions):
            raise HTTPException(403)
    if bad=='revoked':
        with pytest.raises(HTTPException):
            gap.recover(plan,batch,rows,dict(threshold=.5),[],validate,infer)
    else:
        assert not gap.recover(plan,batch,rows,dict(threshold=.5),[],validate,infer)['interval_confirmed']
    assert len(batch)==len(rows)==2 and not any(r['alarm'] for r in rows)


def test_previous_interval_survives_batch_but_not_a_split_clock():
    first,rows=group()
    second=Capture()
    second.append(first.pop())
    second.media=[first.media.pop()]
    second.interval=first.interval
    review=gap.Review()
    assert review.plan(first,rows[:1],.5) is None
    assert review.plan(second,rows[1:],.5)[1]=='end'
    batch,_=group()
    batch.media[0]=(UNKNOWN,10)
    a,b=Timeline().sections(batch)
    assert not a.interval and b.interval==batch.interval
    assert gap.Review().plan(b,[row(.35)],.5) is None


def packet(number,tick,skipped=False):
    frame=b'\xff\xd8'+bytes([number])+b'\xff\xd9'
    if skipped:
        return struct.pack('>qIqI',tick,number|(1<<31),tick,len(frame))+frame
    return struct.pack('>qII',tick,number,len(frame))+frame


def read_gap(gap_ticks,extended):
    src,dst=os.pipe()
    t=iter([0,300000])
    pipe=CameraPipe(True,lambda tick=None: AT+timedelta(microseconds=next(t) if tick is None else int(tick*1e6)),
                    interval_review=extended)
    with os.fdopen(dst,'wb') as out:
        out.write(packet(1,0))
        for i,v in enumerate(gap_ticks):
            out.write(packet(i+2,v,True))
        out.write(packet(len(gap_ticks)+2,300000))
    with os.fdopen(src,'rb') as stream:
        for _ in range(3*(len(gap_ticks)+2)):
            last=pipe.read(stream)
    return [x[3] for x in pipe.interval],last[-1]


def test_wire_budget_and_legacy_mode_are_independent():
    seen,prior=read_gap([70000,140000,210000],True)
    assert seen==[2,3,4] and prior[3]==4
    assert read_gap([210000,90000],True)==([],None)
    assert read_gap([70000,70000,210000],True)==([],None)
    assert not read_gap([190000],False)[0]
    with pytest.raises(ValueError):
        read_gap([100000,200000],False)
    with pytest.raises(ValueError):
        read_gap(range(40000,250000,50000),True)
