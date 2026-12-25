"""Alternative local evidence must never change an earlier event or count reflections twice."""
import os
import subprocess
import pytest

from scripts import fire_peak_rank as rank, fire_peak_score as score

A = [.2,.1,.24,.15]
B = [.5,.3,.55,.35]


def test_distinct_model_evidence_is_required():
    assert not rank.cluster([[[.9,A]],[],[[.9,A]],[]])
    assert not rank.cluster([[],[[.9,A]],[],[[.9,A]]])
    assert not rank.cluster([[[.88,A]],[[.8,B]],[[.9,A]],[[.8,B]]])
    one, = rank.cluster([[[.9,A],[.87,A]],[[.8,A]],[],[]])
    assert one['values']==[.9,.8,0.,0.] and one['rank']==[1,1,None,None]
    assert one['box']==pytest.approx(A)
    assert not score.choose([dict(one,local=1.)],'three',[])


@pytest.mark.parametrize('bank',[[[1.01,A]],[[.5,[.1,.2,.1,.3]]],[[float('nan'),A]]])
def test_bad_candidates_never_reach_classifier(bank):
    with pytest.raises(ValueError):
        rank.cluster([[],bank,[],[]])


def test_allow_a_second_position_without_counting_duplicates():
    banks = [[[.7,A],[.5,B]],[[.65,A],[.44,B]],[[.8,A],[.4,B]],[[.9,A],[.3,B]]]
    items = rank.cluster(banks)
    assert len(items)==2 and items[1]['rank']==[2,2,2,2]
    items[0]['local'],items[1]['local'] = -.3,.18
    assert score.choose(items,'existing',[]) is None
    assert score.choose(items,'geometry',[])==items[0]
    assert score.choose(items,'four',[])==items[1]
    assert score.choose(items,'new_area',None) is None
    assert score.choose(items,'new_area',[A])==items[1]
    assert score.choose(items,'new_area',[B]) is None
    items[1]['local'] = float('inf')
    with pytest.raises(ValueError):
        score.choose(items,'semantic',[])


def test_only_earlier_photos_in_the_same_view_and_time_range():
    series = lambda times:[dict(stamp=t,id=str(t)) for t in times]
    frames = {'camera/a':series([201,321,442]),'camera/b':series([250,310]),
              'days/b':series([24*3600]),'days/a':series([24*3600-60])}
    seen = score.preceding(frames,{'camera/a/0':[dict(box=A)],'camera/b/1':[dict(box=B)],
                                   'days/a/0':[dict(box=B)]})
    assert seen['camera/a/0'] is None and seen['camera/a/1']==[A]
    assert seen['camera/a/2'] is None and seen['camera/b/1']==[]
    assert seen['days/b/0']==[B]


def test_oracle_bounds_are_not_predictions():
    banks = [[[.6,B],[.001,A]],[],[],[]]
    upper = score.oracle(banks,[A])
    assert not upper['1x1'] and upper['1x3'] and not rank.cluster(banks)
    assert not any(score.oracle(banks,[]).values())


def test_oracle_cannot_override_an_earlier_or_simultaneous_bad_alert():
    from scripts.fire_peak_ceiling import stages
    event = dict(first_deadline=160,first=None,prior_prompt=False)
    banks = [[[.4,A]],[],[],[]]
    def test(e,stamp=160):
        return stages(e,stamp,True,True,banks,[],[A])
    assert test(event)['top']
    assert not test(dict(event,first=160))['unobstructed']
    assert not test(dict(event,prior_prompt=True))['unobstructed']
    assert not test(event,161)['clock']
    assert not test(event)['merged']


def test_relative_comparison_requires_distinct_history_in_the_same_sequence():
    from scripts import fire_peak_delta as delta
    assert not delta.compare(.6,[.01,-.01])
    assert not delta.compare(.6,[-.3])
    assert not delta.compare(-.1,[-.25,-.9])
    assert delta.compare(-.1,[-.25,-.3])
    with pytest.raises(ValueError):
        delta.compare(-.1,[-.25,float('nan')])
    sites = {'camera/a':[dict(id=str(t),stamp=t) for t in (10,70,130,260,320)]}
    candidates = {f'camera/a/{i}':[dict(values=[.2,.4,.08,0.])] for i in range(5)}
    plan = delta.plan(sites,candidates)
    assert sorted(plan)==['camera/a/2/0','camera/a/4/0']
    assert [t for t,_,_ in plan['camera/a/2/0'][2]]==[10,70]
    assert [t for t,_,_ in plan['camera/a/4/0'][2]]==[70,130,260]


@pytest.mark.skipif(not os.getenv('GA_SMOKE_PYTHON'),reason='Needs local detector libraries')
def test_replay_coordinates_and_exposure_eligibility():
    subprocess.run([os.environ['GA_SMOKE_PYTHON'],'-B','-c',"""
import numpy as np
from scripts import fire_peak_capture as c
raw = np.array([[.01,.5,.06,.57,.6],[.012,.501,.062,.571,.55],
                [.2,.2,.7,.8,.95],[.25,.32,.27,.35,.45]])
a,b = c.keep(raw,True)
assert np.allclose(a[1],[.94,.50,.99,.57]) and np.allclose(c.restore(b[1]),raw[3,:4])
assert c.enabled(dict(primary=.03,secondary=.02)) and not c.enabled(dict(primary=.01,secondary=.02))
assert not c.enabled(dict(primary=.01,secondary=.75,temporal=True))
assert not c.enabled(dict(primary=.5,secondary=.3))
assert not c.enabled(dict(primary=.01,secondary=.01,onset=0))
try:
    c.verify(dict(key='k',sha='other',banks=[[],[],[],[]]),'k',(0,0,0,dict(sha='photo')))
except ValueError:
    pass
else:
    raise AssertionError('Mismatched record accepted')
"""],check=True,timeout=45)
