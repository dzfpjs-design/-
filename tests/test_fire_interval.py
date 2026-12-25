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


@pytest.mark.parametrize('error', [TimeoutError, BrokenPipeError, EOFError, HTTPException, ValueError])
def test_first_verified_photo_survives_only_transient_failures(error):
    batch, rows = group()
    plan = gap.Review().plan(batch, rows, .5)
    first = plan[2][0]
    calls = []
    def infer(images, *args):
        calls.append(images)
        if len(calls) == 1:
            return [row(.60, pair_aligned=True), row(.33)]
        raise error(403)
    args = plan, batch, rows, dict(threshold=.5), [], lambda: None, infer
    if error in (ValueError, HTTPException):
        with pytest.raises(error):
            gap.recover(*args)
        assert len(batch) == len(rows) == 2
        return
    assert gap.recover(*args) == dict(interval_checked=1, interval_confirmed=1, failed=1)
    assert len(calls) == 2 and len(batch) == len(rows) == len(batch.media) == 3
    assert batch[1] == first[:2] and batch.media[1] == first[2:] and rows[1]['alarm']


def test_revocation_during_timeout_invalidates_the_earlier_pair():
    batch, rows = group()
    plan = gap.Review().plan(batch, rows, .5)
    calls = []
    def validate():
        if len(calls) == 2:
            raise HTTPException(403)
    def infer(images, *args):
        calls.append(images)
        if len(calls) == 2:
            raise TimeoutError
        return [row(.60, pair_aligned=True), row(.33)]
    with pytest.raises(HTTPException):
        gap.recover(plan, batch, rows, dict(threshold=.5), [], validate, infer)
    assert len(batch) == len(rows) == len(batch.media) == 2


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


def split_opening():
    # The first flush expires before the next routine sample is received.
    first,second=Capture(),Capture()
    first.append((AT,b'opening'))
    first.media=[(0,1)]
    second.append((AT+timedelta(milliseconds=1700),b'latest'))
    second.media=[(1700000,3)]
    second.interval[3]=[(AT+timedelta(milliseconds=100),b'candidate',100000,2)]
    return first,second


def test_split_opening_rescores_original_pair_and_inserts_only_the_skipped_frame():
    first,second=split_opening()
    first_rows=[row(.43)]
    rows=[row(.1,box=[.6,.6,.9,.9])]
    review=gap.Review()
    assert review.plan(first,first_rows,.5) is None
    plan=review.plan(second,rows,.5)
    assert plan is not None and review.previous is None
    candidate=second.interval[3][0][:2]
    checks=[]
    def infer(pair,context,pins,validate):
        assert pair==[(AT,b'opening'),candidate] and context['_check_pairs']
        checks.append('infer')
        return [row(.41,pair_aligned=True),row(.58)]
    stats=gap.recover(plan,second,rows,dict(threshold=.5),[],lambda:checks.append('validate'),infer)
    assert checks==['validate','infer','validate']
    assert stats==dict(interval_checked=1,interval_confirmed=1)
    assert first==[(AT,b'opening')] and first_rows==[row(.43)]
    assert second==[candidate,(AT+timedelta(milliseconds=1700),b'latest')]
    assert second.media==[(100000,2),(1700000,3)]
    assert rows[0]['alarm'] and not rows[1]['alarm']
    assert rows[0]['media_clock']==dict(pts_us=100000,ordinal=2)
    assert rows[0]['adjacent']==dict(side='start',trigger_ordinal=1,trigger_pts_us=0,
        trigger_sha=sha256(b'opening').hexdigest(),trigger_probability=.43)
    assert review.plan(*group(),.5) is None


@pytest.mark.parametrize('problem',['missing clock','media gap','receive gap','late frame',
                                    'media reversal','receive reversal','different view','broken timeline',
                                    'new source','primary alarm','weak'])
def test_split_opening_never_bypasses_clock_or_signal_checks(problem):
    first,second=split_opening()
    opening=row(.39 if problem=='weak' else .43,view_changed=problem=='different view')
    if problem=='missing clock':
        first.media[0]=(UNKNOWN,1)
    if problem=='media gap':
        second.media[0]=(2000001,3)
    if problem=='receive gap':
        second[0]=(AT+timedelta(seconds=2,microseconds=1),b'latest')
    if problem=='media reversal':
        second.media[0]=(-1,3)
    if problem=='receive reversal':
        second[0]=(AT-timedelta(microseconds=1),b'latest')
    if problem=='late frame':
        second.interval[3][0]=(AT+timedelta(milliseconds=251),b'candidate',250001,2)
    review=gap.Review()
    assert review.plan(first,[opening],.5) is None
    if problem=='broken timeline':
        review.previous=None
    if problem=='new source':
        review=gap.Review()
    assert review.plan(second,[row(.65 if problem=='primary alarm' else .1)],.5) is None
    assert not review.spent and (review.previous is None or review.previous.raw is None)


def test_split_opening_revocation_after_rescore_keeps_history_unchanged():
    first,second=split_opening()
    rows=[row(.1)]
    review=gap.Review()
    review.plan(first,[row(.43)],.5)
    plan=review.plan(second,rows,.5)
    assert plan is not None
    permissions=iter([True,False])
    def validate():
        if not next(permissions):
            raise HTTPException(403)
    with pytest.raises(HTTPException):
        gap.recover(plan,second,rows,dict(threshold=.5),[],validate,
                    lambda *_:[row(.43,pair_aligned=True),row(.58)])
    assert rows==[row(.1)] and len(second)==1 and second.media==[(1700000,3)]


def test_split_opening_keeps_end_check_if_successor_is_unavailable():
    first,second=split_opening()
    second.media[0]=(1700000,5)
    second.interval={5:[(AT+timedelta(milliseconds=1600),b'tail',1600000,4)]}
    review=gap.Review()
    review.plan(first,[row(.43)],.5)
    assert review.plan(second,[row(.33)],.5)[1]=='end'


def packet(number,tick,skipped=False):
    frame=b'\xff\xd8'+bytes([number])+b'\xff\xd9'
    if skipped:
        return struct.pack('>qIqI',tick,number|(1<<31),tick,len(frame))+frame
    return struct.pack('>qII',tick,number,len(frame))+frame


def wire_batches(gap_ticks,extended,last_tick):
    src,dst=os.pipe()
    t=iter([0,last_tick])
    pipe=CameraPipe(True,lambda tick=None: AT+timedelta(microseconds=next(t) if tick is None else int(tick*1e6)),
                    interval_review=extended)
    with os.fdopen(dst,'wb') as out:
        out.write(packet(1,0))
        for i,v in enumerate(gap_ticks):
            out.write(packet(i+2,v,True))
        out.write(packet(len(gap_ticks)+2,last_tick))
    batches=[]
    with os.fdopen(src,'rb') as stream:
        for _ in range(3*(len(gap_ticks)+2)):
            last=pipe.read(stream)
            if last is not None:
                stamp,image,media,earlier=last
                batch=Capture()
                batch.append((stamp,image))
                batch.media.append(media)
                if pipe.interval:
                    batch.interval[media[1]]=pipe.interval
                batches.append(batch)
    return batches,earlier


def read_gap(gap_ticks,extended):
    (_,last),earlier=wire_batches(gap_ticks,extended,300000)
    return [x[3] for frames in last.interval.values() for x in frames],earlier


@pytest.mark.parametrize('enabled',[True,False])
def test_opening_packet_across_flush_requires_extended_sampling(enabled):
    (first,second),earlier=wire_batches([100000],enabled,1700000)
    assert earlier is None
    review=gap.Review()
    assert review.plan(first,[row(.43)],.5) is None
    plan=review.plan(second,[row(.1)],.5)
    assert (plan is not None)==enabled
    assert review.previous is None or review.previous.raw is None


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


def later_pair():
    first,second=split_opening()
    first.media=[(0,101)]
    second.media=[(1700000,109)]
    second.interval={109:[(*second.interval[3][0][:3],102)]}
    return first,second


def test_midstream_successor_uses_one_stable_pair_even_after_a_tail_check():
    first,second=later_pair()
    review=gap.Review()
    assert review.plan(*group(),.5)[1]=='end'
    assert review.plan(first,[row(.43,view_stable=True)],.5) is None
    rows=[row(.1,view_stable=True)]
    plan=review.plan(second,rows,.5)
    assert plan[1]=='start' and len(plan[2])==1
    assert review.spent and review.followed and review.previous is None
    assert review.plan(*group(),.5) is None
    def rescore(pair,*args):
        assert pair==[first[0],second.interval[109][0][:2]]
        return [row(.43,pair_aligned=True),row(.61)]
    gap.recover(plan,second,rows,dict(threshold=.5),[],lambda:None,rescore)
    assert second.media==[(100000,102),(1700000,109)]
    assert rows[0]['adjacent']['trigger_ordinal']==101
    assert rows[0]['alarm'] and not rows[1]['alarm']


@pytest.mark.parametrize('bad',['checking','transition','hidden','failed','last changed',
                                'moved','duplicate','gap','late','revoked','discontinuity'])
def test_midstream_follow_does_not_inherit_trust(bad):
    first,second=later_pair()
    start,stop=row(.45,view_stable=True),row(.1,view_stable=True)
    at,raw,pts,n=second.interval[109][0]
    if bad=='checking':
        start.pop('view_stable')
    if bad in ('transition','failed'):
        start['view_check']=bad
    if bad=='last changed':
        stop['view_changed']=True
    if bad=='hidden':
        stop['view_unverified']=True
    if bad=='moved':
        stop['view_stable']=False
    if bad=='duplicate':
        raw=first[0][1]
    if bad=='gap':
        n+=1
    if bad=='late':
        pts=250001
    second.interval[109]=[(at,raw,pts,n)]
    review=gap.Review()
    review.plan(first,[start],.5)
    if bad=='discontinuity':
        review.previous=None
    rows=[stop]
    plan=review.plan(second,rows,.5)
    if bad=='revoked':
        def deny(*args):
            raise HTTPException(403)
        with pytest.raises(HTTPException):
            gap.recover(plan,second,rows,dict(threshold=.5),[],deny,lambda *_:pytest.fail())
        assert len(rows)==len(second)==1
    else:
        assert plan is None and not review.followed


def test_interval_confirmation_rejects_recomputed_transition():
    batch,rows=group(initial=True)
    plan=gap.Review().plan(batch,rows,.5)
    def infer(*args):
        return [row(.41,pair_aligned=True),row(.61,view_check='transition')]
    stats=gap.recover(plan,batch,rows,dict(threshold=.5),[],lambda:None,infer)
    assert not stats['interval_confirmed'] and len(rows)==2
