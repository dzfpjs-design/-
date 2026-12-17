"""The detector must respond and locate smoke in the same labelled frame."""
import pytest

from scripts.fire_localization import measure, normalize, overlap

BOX=[10,20,20,40]
MATCH=[.1,.1,.2,.2]
LABELS={'a.jpg':BOX,'b.jpg':BOX}


def frame(name,t,*,box=MATCH,score=.5):
    return dict(file=name,fire_id='one',group='camera',t=t,sha256='s',truth=1,
        prediction=dict(yolo11n=score,box=box,yolov8s=.41,second_box=MATCH,yolo11s=.5,
                        candidate_box=None,primary_or_review=True,review_box=box))


def size(_):
    return 100,200


def test_using_iou_not_just_image_level_response():
    rows=[frame('a.jpg',0,box=[0.,0.,.1,.1]),frame('b.jpg',180)]
    result=measure(rows,LABELS,size)
    assert result['labelled_groups']==result['labelled_early']==1
    assert result['labelled_frames']==2
    assert result['methods']['primary_or_review']==dict(responded=1,loose=1,located=1,early=0)
    assert result['methods']['yolo11n']==result['methods']['primary_or_review']
    assert result['methods']['yolov8s']['responded']==0
    assert result['methods']['yolo11s']==dict(responded=1,loose=0,located=0,early=0)
    assert result['details'][0]['iou']['primary_or_review']==0


def test_missing_labels_are_not_misses_or_false_positives():
    rows=[frame('a.jpg',60),frame('b.jpg',5),frame('other.jpg',10)]
    result=measure(rows,LABELS,size,omitted_frames=['camera/b'])
    assert result['omitted_frames']==1 and result['labelled_frames']==1
    assert result['methods']['yolo11n']['early']==1
    with pytest.raises(ValueError,match='No matching'):
        measure(rows,LABELS,size,omitted_groups=['camera'])
    with pytest.raises(ValueError,match='Repeated'):
        measure(rows*2,LABELS,size)


@pytest.mark.parametrize('bad',[None,[0,0,1,2],[.5,.5,.5,.6],[0,False,1,1],[0,0,1,float('nan')]])
def test_reject_invalid_extent(bad):
    with pytest.raises(ValueError):
        normalize(bad)


def test_size_order_and_overlap():
    assert normalize(BOX,*size(None))==tuple(MATCH)
    assert overlap([0,0,.6,1],[0,0,1,1])==pytest.approx(.6)

def test_tile_merge_respects_event_identity_and_never_optimizes_against_label():
    rows=[dict(frame('a.jpg',60,box=None),sha256='a'),dict(frame('b.jpg',180),sha256='b')]
    tiles={'a':dict(score=.5,box=MATCH),'b':dict(score=.95,box=[0.,0.,.1,.1])}
    result=measure(rows,LABELS,size,tiles=tiles)
    assert result['methods']['primary_or_review']['early']==0
    assert result['methods']['dual_plus_crop']==dict(responded=1,loose=1,located=1,early=1)
    assert result['details'][1]['iou']['crop']==0.
    assert result['details'][0]['iou']['crop']==1.
