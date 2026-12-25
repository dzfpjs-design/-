"""Protect evaluation from false negative labels and unselected archive entries."""
from types import SimpleNamespace

import pytest

from scripts import fire_control_truth as truth, fire_control_panels as panel


def member(name,start):
    return SimpleNamespace(filename=name,header_offset=start,file_size=25,compress_type=8,
                           compress_size=20,flag_bits=0)


def test_fetch_only_adjacent_control_labels():
    labels = [member(name,i*160) for i,name in enumerate(['A','B','untouched','C','other'])]
    spans = truth.runs(labels,{'A','B','C'})
    assert [(a,b) for a,b,_ in spans]==[(0,320),(480,640)]
    assert [m.filename for _,_,items in spans for m in items]==['A','B','C']
    labels[3].filename = 'A'
    with pytest.raises(ValueError,match='Invalid annotation'):
        truth.runs(labels,{'A','B'})


def test_rejected_member_with_unbounded_or_encrypted_payload():
    labels = [member('A',0),member('B',1000)]
    with pytest.raises(ValueError,match='range'):
        truth.runs(labels,{'A'})
    labels[0].flag_bits=1
    with pytest.raises(ValueError,match='Invalid annotation'):
        truth.runs(labels,{'A'})


def test_intersection_does_not_prove_alignment_and_no_box_is_unknown():
    signal = dict(source_box=False,picks=dict(first_change=[.2,.2,.5,.5]))
    missing = truth.classify(signal,[])
    assert missing['overlaps']['first_change'] is None
    rows = [missing,truth.classify(signal,[[.4,.4,.6,.6]]),
            truth.classify(signal,[[.6,.6,.8,.8],[.2,.2,.5,.5]]),
            truth.classify(dict(signal,source_box=True),[])]
    counts = truth.summarize(rows)
    assert counts['any_source']==3 and counts['reference']==1
    assert counts['methods']['first_change']==dict(prompts=4,annotated=2,aligned=1,
                                                   overlapping=2,reference=1,unknown=1)


@pytest.mark.parametrize('source,boxes,expected',[(False,[],'unconfirmed'),(True,[],'disputed'),
                                                 (False,[[.2,.2,.3,.3]],'disputed')])
def test_whole_camera_remains_ineligible_for_false_alarm_scoring(source,boxes,expected):
    rows = [dict(at=t,image=str(t),source_box=False,boxes=[],
                 picks={'first_change':[.1,.1,.2,.2]} if t!=60 else {}) for t in (0,60,120,241)]
    rows[1].update(source_box=source,boxes=boxes)
    result = panel.evidence(rows)
    assert result['status']==expected
    assert result['episodes']==[[0,2],[3]]
    assert not result['false_alarm_rate'] and not result['negative_training']
    assert len(result['images'])==4


@pytest.mark.parametrize('second',[[0,.1,.08,.11],[.1,.05,.97,1.],[.9,.8,.96,.89]])
def test_zoom_contains_entire_reference_and_prompt(second):
    boxes = [[.86,.81,.88,.84],second]
    x,y,size = panel.viewport(boxes)
    assert 0<=x<=1-size and 0<=y<=1-size
    assert all(x<=l<r<=x+size and y<=t<b<=y+size for l,t,r,b in boxes)
