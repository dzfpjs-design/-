"""Matched exposure, holdout and first-prompt safeguards."""
import os
import subprocess

import pytest

from scripts import fire_matched_background as data, fire_matched_fit as fit
from scripts import fire_matched_review as review


def series():
    return {t:dict(group='a',split='train',t=t,box=[.1,.1,.3,.3] if t>=0 else None,
                   digest=str(t),target=t>=0,stamp=3000+t)
            for t in [-1920,-1800,-840,-780,-720,-660,-600,-120,-60,0,60,120]}


@pytest.mark.parametrize('gap',[60,120])
def test_reference_only_photos_are_usable_but_not_training_targets(gap):
    rows = series()
    now,prior,negative,past = next(data.intervals(rows,0,gap))
    assert now['target'] and not any(x['target'] for x in (prior,negative,past))
    assert now['stamp']-prior['stamp']==negative['stamp']-past['stamp']==gap
    assert -1800<=past['t']<negative['t']<=-600
    assert not list(data.intervals({k:v for k,v in rows.items() if k!=-gap},0,gap))
    rows[0]['box'] = None
    assert not list(data.intervals(rows,gap,gap))


@pytest.mark.parametrize('field,bad',[('split','val'),('stamp',2339),('box',[0.,0.,.1,.1]),
                                      ('group','b'),('t',-661)])
def test_no_misaligned_or_contradictory_background(field,bad):
    rows = series()
    rows[-660][field] = bad
    with pytest.raises(ValueError,match='Inconsistent'):
        next(data.intervals(rows,0,60))


def test_repeated_photo_is_excluded_and_lag_is_not_shortened():
    rows = series()
    rows[-660]['digest'] = rows[0]['digest']
    assert all(-660 not in [r['t'] for r in p] for p in data.intervals(rows,0,60))
    with pytest.raises(ValueError,match='Unsupported'):
        next(data.intervals(rows,0,90))
    assert [fit.bucket(t) for t in (-1,0,58,59,60,61,62,118,119,120,121)]==[
        None,None,None,60,60,60,None,None,120,120,None]


def test_both_appearance_and_change_must_agree():
    values = dict(early=-.01,difference=1.,change=1.,appearance=1.,start=1.)
    assert set(fit.decisions(values))=={'old_change','change','appearance','start'}
    values.update(early=.1,start=-.1)
    assert 'both' in fit.decisions(values) and 'first_change' not in fit.decisions(values)
    values.update(change=-.2,start=0.)
    assert 'both' not in fit.decisions(values) and 'first_change' in fit.decisions(values)


def test_uncertain_interval_is_distinct_from_confirmed_endpoint():
    assert review.classify(59,60,180,[])=='早于最后无烟判读'
    assert review.classify(60,60,180,[])=='无烟判读当帧缺框'
    assert review.classify(60,60,180,[[.2,.1,.3,.2]])=='无烟判读与烟框冲突'
    assert review.classify(120,60,180,[[.2,.1,.3,.2]])=='在两次人工判读之间'
    with pytest.raises(ValueError):
        review.classify(180,60,180,[])


def test_geometry_and_dispute_labels_in_private_review():
    frame = dict(size=[1280,853],at=60,offset=-60,side='L',file='frame.jpg',boxes=[[.2,.1,.3,.2]],
                 prompts={'early':dict(box=[.19,.09,.3,.2])})
    html = review.tile(frame,0,0,'frames/')
    assert 'aspect-ratio:1280/853' in html and '判无烟 · 有烟框' in html
    assert html.count('<rect')==2 and 'href="frames/frame.jpg"' in html


@pytest.mark.skipif(not os.getenv('GA_SMOKE_PYTHON'),reason='Requires local NumPy')
def test_training_uses_only_matching_gap_and_omits_marked_history_for_start():
    subprocess.run([os.environ['GA_SMOKE_PYTHON'],'-B','-c',"""
from scripts import fire_matched_fit as f
import numpy as np
p = dict(triples=[dict(site='a',elapsed=0),dict(site='b',elapsed=60),
                  dict(site='b',elapsed=0),dict(site='b',elapsed=0)])
z = np.tile(np.eye(4),(4,1))
keys = {(i,120 if i==3 else 60):list(range(i*4,i*4+4)) for i in range(4)}
g = dict(indices=[1,2,3],omitted=['a'])
now = f.train(keys,z,g,60,'change',p)
assert now['indices']==[1,2]
assert f.train(keys,z,g,60,'start',p)['indices']==[2]
assert f.train(keys,z,g,120,'start',p)['indices']==[3]
w = np.asarray(now['weights'])
assert (z[0]-z[1])@w+now['bias']>0 and (z[2]-z[3])@w+now['bias']<0
assert len(f.train(keys,z,g,60,'appearance',p)['weights'])==8
z[:4]=20
assert f.train(keys,z,g,60,'change',p)==now
try:
    f.train(keys,z,dict(indices=[0,1],omitted=['a']),60,'start',p)
except ValueError as e:
    assert 'held camera' in str(e)
else:
    raise AssertionError('training crossed a held station')
"""],check=True)
