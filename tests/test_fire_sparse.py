"""Discontinuities must still be recorded even when an existing alarm can receive a new report."""
from datetime import timedelta
from io import BytesIO

from PIL import Image
import pytest

from generic_agents.fire_sparse import adjacent,background,consistent,same_scene,sample


BOX = [.01,.7,.04,.74]


def frame(k,pts):
    return dict(segment_batch=k,media_clock=dict(ordinal=k,pts_us=pts),box=BOX)


@pytest.mark.parametrize('millis,pts,ok',[(2000,2000000,False),(2700,2600000,True),
    (2700,None,False),(2800,0,False),(3100,5000000,False),(10100,10100000,False),
    (10000,10000000,True),(-3000,3100000,False)])
def test_two_clocks_and_ordinals(millis,pts,ok):
    first = frame(1,0)
    later = frame(2,pts)
    assert adjacent(first,later,timedelta(milliseconds=millis)) is ok
    for key in ('ordinal','segment_batch'):
        other = frame(2,pts)
        (other if key=='segment_batch' else other['media_clock'])[key] = 3
        assert not adjacent(first,other,timedelta(milliseconds=millis))


def test_anchor_blocks_walking_across_the_views():
    a,b,c = [BOX,[.019,.7,.049,.74],[.028,.7,.058,.74]]
    assert consistent(a,b,.5) and consistent(b,c,.5) and not consistent(a,c,.4)


def test_degraded_or_multiple_targets_have_no_candidate():
    result = dict(category='alert',alarm=True,visibility='detail',box=BOX,follow_up_box=BOX,
                  media_clock=frame(1,0)['media_clock'],secondary_score=.45,secondary_box=BOX)
    def qualify(**extra):
        return sample('s','r',1,{**result,**extra},'photo')
    assert qualify()['single_sample']
    for bad in [dict(other_primary=[{}]),dict(secondary_score=None),dict(secondary_box=[.6,.7,.63,.74]),
                dict(observation_issue='frozen'),dict(learned=True),dict(view_changed=True),
                dict(view_check='unconfirmed'), dict(view_check='transition'), dict(comparison_failed=True),
                dict(signal_missing=True),dict(visibility='limited'),dict(category='broad'),dict(media_clock=None)]:
        assert not qualify(**bad)


def test_changed_background_cannot_keep_a_task():
    def frame_at(x):
        image = Image.new('L',(240,160),50)
        image.paste(192,(x,30,x+45,120))
        out = BytesIO()
        image.save(out,format='JPEG')
        return background(out.getvalue())
    assert not same_scene(frame_at(0),frame_at(120))
    assert same_scene(frame_at(0),frame_at(0))
