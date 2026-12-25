"""Small-region review, bounded additions, and no credit for missing history."""
import pytest

from generic_agents import fire_watch_focus as focus
from scripts import fire_secondary_capture as capture, fire_secondary_regions as regions
from scripts import fire_secondary_history as history, fire_secondary_score as score


def earlier():
    return dict(smoke_probability=.39,secondary_score=.1,threshold=.5,follow_up=False,box=[.2,.1,.25,.15])


def later():
    return dict(smoke_probability=.09,secondary_score=.68,secondary_box=[.38,.13,.42,.17],
                visibility='detail',alarm=False,follow_up=False,category='weak',support_count=0,
                observation_issue='single_frame')


@pytest.mark.parametrize('changed',[
    dict(smoke_probability=.2),dict(secondary_score=.49),dict(secondary_score=True),
    dict(secondary_box=None),dict(secondary_box=[.24,.11,.29,.19]),
    dict(secondary_box=[.26,.11,.3,.18]),dict(secondary_box=[.5,.1,.98,.2]),
    dict(alarm=True),dict(learned=True),dict(signal_missing=True),
    dict(visibility='limited'),dict(view_changed=True),dict(comparison_failed=True),
    dict(temporal_review=True),dict(support_count=2),dict(observation_issue='frozen')])
def test_only_small_clear_and_separate_new_detail(changed):
    assert focus.separate_detail(earlier(),later())
    assert not focus.separate_detail(earlier(),dict(later(),**changed))


@pytest.mark.parametrize('changed',[
    dict(smoke_probability=.19),dict(smoke_probability=.5),dict(secondary_score=.5),
    dict(threshold=.51),dict(box=None),dict(follow_up=True),dict(box=[.1,.1,.7,.7])])
def test_do_not_spend_an_extra_slot_after_unqualified_initial_evidence(changed):
    assert not focus.separate_detail(dict(earlier(),**changed),later())


def test_past_observations_cannot_be_borrowed_from_another_camera_or_the_future():
    def rows(*times):
        return [dict(stamp=t,id=str(t)) for t in times]
    cases = {'camera/one':rows(1,60,120,121,180,181,300),'camera/two':rows(150)}
    values = {'camera/one/4':.25}
    manifest = dict(frames={'camera/one/4':dict(crop=[0.,0.,.1,.1])})
    feed,stamp,context = history.proposed(cases,manifest,values)['camera/one/4']
    assert (feed,stamp)==('camera/one',180)
    assert [t for t,_,_ in context]==[60,120,121]
    with pytest.raises(ValueError):
        history.timeline({'camera/one':rows(10,10)})
    assert history.decide([-.1,0.])
    assert not history.decide([]) and not history.decide([-.1,.01])
    with pytest.raises(ValueError):
        history.decide([float('nan')])


def test_cannot_cancel_baseline_or_score_without_the_correct_box():
    packet = dict(primary=.1,secondary=.5,jpeg='k',secondary_box=[.1,.1,.19,.2])
    item = dict(sha='k',crop=packet['secondary_box'])
    manifest = dict(inventory={'video/x':1},frames={'video/x/0':item})
    v = {'video/x/0':.1}
    assert capture.qualifies(packet) and not capture.qualifies(dict(packet,primary=.2))
    box,modes = score.paired('video/x',[packet],manifest,v)[0]
    assert modes==dict(existing=False,all=True,local=True,local_narrow=True)
    assert not score.modes(.1,[.1,.1,.6,.85])['local_narrow']
    assert not score.modes(0.,box)['local']
    with pytest.raises(ValueError):
        score.paired('video/x',[dict(packet,jpeg='other')],manifest,v)
    with pytest.raises(ValueError):
        score.paired('video/x',[dict(packet,secondary_box=[.3,.1,.4,.2])],manifest,v)
    with pytest.raises(ValueError):
        score.modes(.1,None)


def test_unconfirmed_history_has_no_new_trigger_or_change_to_baseline():
    key = 'camera/a/0'
    manifest = dict(inventory={'camera/a':1},frames={key:dict(crop=[.1,.1,.2,.2])})
    args = ('camera/a',[dict(primary=.1,secondary=.6)],manifest,{key:.5})
    assert score.paired(*args,{key:False})[0][1]==dict(existing=False,all=True,local=True,local_narrow=False)
    with pytest.raises(ValueError):
        score.paired(*args,{})


def test_interval_counts_never_merge_across_a_camera_break():
    stats = score.timing([10,70,220,280],[True,False,True,False])
    assert stats['consecutive']==2 and stats['five_minutes']==1 and stats['paired_seconds']==0


@pytest.mark.parametrize('change',[dict(run='x'),dict(seconds=0.),dict(seconds=float('inf')),
                                    dict(scores={'unknown':1.}),dict(scores={'a':float('nan')})])
def test_damaged_checkpoints_are_not_replayed_as_negative(change):
    part = dict(run='r',scores={'a':.22},seconds=2.)
    regions.validate(part,'r',['a'])
    with pytest.raises(ValueError):
        regions.validate(dict(part,**change),'r',['a'])
