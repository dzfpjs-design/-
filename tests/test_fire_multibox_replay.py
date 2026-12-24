"""Synthetic detector tensors and offline score arithmetic, without an engine or archive."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('cv2')
Image = pytest.importorskip('PIL.Image')
from scripts import fire_multibox_replay as replay, fire_multibox_score as score


SIZE = (128, 64)
TILE = (32, 16, 96, 48)
LEFT = [.3125, .3125, .4375, .4375]
RIGHT = [.5625, .5625, .6875, .6875]


class Engine:
    def __init__(self, *anchors):
        self.values = np.asarray(anchors, dtype=np.float32).T[None]
        self.calls = 0

    def run(self, outputs, inputs):
        self.calls += 1
        assert self.calls == 1
        assert outputs is None
        self.tensor = inputs['photo']
        return [self.values]


def extract(*anchors):
    engine = Engine(*anchors)
    net = SimpleNamespace(model=engine, name='photo', size=64)
    bgr = np.full((16,32,3), [25, 50, 200], dtype=np.uint8)
    result = replay.extract(net, bgr, TILE, SIZE)
    assert engine.calls == 1
    return result, engine.tensor


def output(*boxes):
    rows = [dict(score=s,box=b) for s,b in boxes]
    return dict(peak=list(boxes[0]) if boxes else [.01,None], proposals=rows, valid=len(rows))


def views():
    return [[output() for _ in range(3)] for _ in range(5)]


def test_capture_keeps_original_output_and_declines_a_second_inference():
    engine = Engine((1,2,3,4,.5))
    captured = replay.Capture(engine)
    assert captured.run(None,{'photo':None})[0] is captured.raw is engine.values
    with pytest.raises(ValueError,match='repeated'):
        captured.run(None,{'photo':None})
    assert engine.calls == 1


def test_single_forward_preserves_rgb_letterbox_peak_and_native_tile_projection():
    result, tensor = extract((48,40,16,8,.5),(16,24,16,8,.75),(26,24,4,4,.049))
    assert tensor.shape == (1,3,64,64) and tensor.dtype == np.float32
    np.testing.assert_allclose(tensor[0,:,15,1], [114/255]*3)
    np.testing.assert_allclose(tensor[0,:,16,1], np.array([200,50,25])/255)
    assert result == output((.75,LEFT),(.5,RIGHT))


def test_highest_anchor_in_padding_stays_empty_but_lower_valid_boxes_are_saved():
    result,_ = extract((32,1,16,2,.875),(16,24,16,8,.75),(64,48,16,8,.05))
    assert result['peak'] == [.875,None]
    assert result['valid'] == 2
    assert result['proposals'][0] == dict(score=.75,box=LEFT)
    assert result['proposals'][1]['score'] == pytest.approx(.05)
    assert result['proposals'][1]['box'] == [.6875,.6875,.75,.75]


def test_nms_ties_are_stable_suppression_is_inclusive_and_suppressed_boxes_do_not_vote():
    # Width 29, center separation 11 gives intersection/union exactly 18/40.
    result,_ = extract((16.5,32,29,8,.75),(27.5,32,29,8,.75),(28.5,32,29,8,.75))
    assert result['valid'] == 3
    assert [p['box'][0] for p in result['proposals']] == [34/128,46/128]
    assert result['peak'][1] == result['proposals'][0]['box']


def test_post_nms_cap_does_not_hide_original_candidate_count():
    boxes = [(4+8*(i%8),18+4*(i//8),2,2,.75) for i in range(35)]
    result,_ = extract(*boxes)
    assert result['valid'] == 35 and len(result['proposals']) == 32


@pytest.mark.parametrize('anchor',[
    (32,32,8,8,np.nan),(32,32,8,8,1.2),(np.inf,32,8,8,.1),(32,32,8,.9),
])
def test_malformed_or_nonfinite_tensor_rejected_even_when_best_box_is_valid(anchor):
    rows = [anchor] if len(anchor)!=5 else [(16,24,16,8,.95),anchor]
    with pytest.raises(ValueError):
        extract(*rows)


def test_replay_rows_bound_to_identity_geometry_and_post_nms_output():
    meta = dict(size=SIZE, id='frame')
    row = dict(input=meta, spec='method', ms=10., views=views())
    row['views'][0][0] = output((.9,LEFT),(.6,RIGHT))
    replay.validate(row,meta,'method')
    for bad in (dict(row,spec='other'),dict(row,input=dict(meta,id='other')),
                dict(row,ms=True),dict(row,ms=np.inf),dict(row,views=row['views'][:-1])):
        with pytest.raises(ValueError):
            replay.validate(bad,meta,'method')
    missing = deepcopy(row)
    missing['views'][1].pop()
    with pytest.raises(ValueError,match='head'):
        replay.validate(missing,meta,'method')
    outside = deepcopy(row)
    outside['views'][1][0] = output((.9,RIGHT))
    with pytest.raises(ValueError):
        replay.validate(outside,meta,'method')


@pytest.mark.parametrize('bad', [
    dict(output((.9,LEFT)), valid=False), dict(output(),valid=1),
    dict(output((.9,LEFT)), peak=[.9,RIGHT]),
    output((.9,LEFT),(.6,LEFT)), output((.6,LEFT),(.8,RIGHT)),
    output((.9,LEFT),(.049,RIGHT)), output((.9,LEFT),(.2,[0.,.1,1.1,.2])),
])
def test_tampered_counts_peaks_bounds_or_duplicate_candidates_rejected(bad):
    meta = dict(size=SIZE)
    row = dict(input=meta, spec='method', ms=.1, views=views())
    row['views'][0][1] = bad
    with pytest.raises(ValueError):
        replay.validate(row,meta,'method')


def test_drift_and_original_alarm_boundary_are_distinct_from_extra_detections():
    assert score.baseline([[(.499,None)]]) == []
    assert score.baseline([[(.5,LEFT)]]) == [dict(score=.5,box=LEFT)]
    with pytest.raises(ValueError, match='without a position'):
        score.baseline([[(.5,None)]])
    stats = score.drift([[(.49999,LEFT),(.7,None)]],
                        [[output((.5,LEFT)),output((.2,RIGHT))]])
    assert stats == dict(heads=2, different_score=1, different_box=1, changed_at_half=2, main=1)


def test_workload_distinguishes_added_alarm_positions_from_new_frames_and_blank_images():
    a,b = dict(box=LEFT),dict(box=RIGHT)
    predictions = dict(first=dict(primary=[a], trial=[a,b]),second=dict(primary=[], trial=[a,b]),
                       blank=dict(primary=[], trial=[]),unchanged=dict(primary=[a,b], trial=[a,b]))
    summary = score.workload(predictions)
    assert summary['trial'] == dict(frames=4, base=2, new_frames=1, more_on_alarm=1,
                                    extra_boxes=3, extra_on_alarm=1)
    assert summary['primary']['extra_boxes'] == 0
    with pytest.raises(ValueError,match='removed'):
        score.workload({'lost':dict(primary=[a],trial=[])})


def test_one_box_cannot_cover_two_labels_in_either_oracle_or_localization():
    frame = {'a':dict(pool='parallel',boxes=[LEFT,[.32,.32,.44,.44]])}
    data = views()
    data[0][0] = output((.75,LEFT))
    upper = score.bounds(frame,{'a':'hash'},{'hash':dict(views=data)})
    for arm in ('peak','all'):
        assert upper[f'total/{arm}/0.5'] == dict(targets=2,matched=1,boxes=1)
    primary = [dict(box=LEFT,score=.75)]
    lower = dict(box=RIGHT,score=.6,witnesses=[(1,0,1),(2,1,0)])
    counts = score.localization(frame,dict(primary={'a':primary}, trial={'a':primary+[lower]}))
    row = counts['multi']['trial']
    assert row['hits'] == row['lower_rank'] == row['off'] == row['on_alarm_extras'] == 1
    assert row['two'] == row['full'] == row['gain'] == row['on_alarm_gain'] == 0


def test_temporal_selection_uses_only_immediately_preceding_compatible_exposure(monkeypatch):
    rows, joins, results = [], {}, {}
    for index in range(4):
        buf = BytesIO()
        Image.new('RGB',SIZE,color=(60*index,0,0)).save(buf,format='JPEG')
        raw = buf.getvalue()
        data = views()
        data[0][1] = data[0][2] = output((.7,RIGHT))
        recorded = [[head['peak'] for head in view] for view in data]
        rows.append((dict(id=index), recorded,raw))
        joins[index] = score.digest(raw)
        results[joins[index]] = dict(views=data)
    monkeypatch.setattr(score.pc.rule,'stable',lambda a,b,*_: b['id']!=2)
    monkeypatch.setattr(score.runtime,'compatible',lambda a,b: b!=rows[-1][2])
    predictions,changes = score.compare(rows,joins,results)
    methods = score.by_method(predictions)
    assert changes['heads']==60 and changes['main']==0
    assert [len(v) for v in methods['all_near_repeat'].values()] == [0,1,0,0]
    assert not any(methods['on_alarm'].values())
    with pytest.raises(ValueError,match='Detached'):
        score.compare(rows,{**joins,0:'changed'},results)
