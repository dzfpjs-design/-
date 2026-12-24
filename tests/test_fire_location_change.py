"""Causal position checks on artificial features. No archive reads or model downloads."""
from copy import deepcopy

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")
from scripts import fire_location_change as change, fire_location_change_score as score


def history():
    frames = [dict(sha=str(i), stamp=i*60, box=None) for i in range(6)]
    frames[-1].update(state="available", count=5, prior=list("01234"), box=[.2,.2,.3,.3])
    return frames


def test_candidates_only_use_recent_distinct_contiguous_exposures():
    frames = history()
    assert change.selection(frames)==[5]
    assert change.selection(frames+[dict(box=None,stamp=0)])==[5]
    frames[-1]["state"]="unstable"
    assert change.selection(frames)==[]
    for key,value in [("count",4),("sha","1"),("prior",list("12345")),("stamp",450)]:
        rows = history()
        rows[-1][key] = value
        with pytest.raises(ValueError):
            change.selection(rows)


def test_localized_change_competes_with_other_places_and_the_same_place_in_the_past():
    frame = np.zeros((20,24,3),dtype=np.float32)
    frame[:,:,0] = 1.
    cloud = np.roll(frame,1,axis=2)
    target = frame.copy()
    target[4:8,6:12] = cloud[4:8,6:12]
    box = [.25,.2,.5,.4]
    def rank(seq):
        return change.measure(seq,box)
    single = rank([frame]*5+[target])
    assert change.increased(single)
    assert not change.increased(rank([frame]*6))
    assert not change.increased(rank([frame]*5+[cloud]))
    repeated = rank([frame]*4+[target,target])
    assert not change.increased(repeated)
    assert single["prior"]==rank([frame]*5+[cloud])["prior"]
    assert not change.increased(dict(now=.95,prior=[.95]*5))
    with pytest.raises(ValueError):
        change.unit(np.zeros_like(frame))
    with pytest.raises(ValueError):
        change.increased(dict(now=float("nan"),prior=[.1]*5))


def test_change_ties_and_clipped_areas_never_pass_for_free():
    flat = np.ones((14,20),np.float32)
    assert change.percentile(flat,[0,0,1,1])==0
    for invalid in ([0,0,0,1],[-.1,0,1,1],[0,0,1,1.2]):
        with pytest.raises(ValueError):
            change.percentile(flat,invalid)


def test_block_processing_preserves_the_order_and_ignores_later_images(monkeypatch,tmp_path):
    frames = history()
    for i in (6,7,8,9):
        frames.append(dict(frames[-1],stamp=i*60,sha=str(i),prior=[str(j) for j in range(i-5,i)]))
    frames[7]["box"] = None
    def image(_,row):
        return change.cv2.imencode(".png",np.full((12,10,3),int(row["sha"]),np.uint8))[1].tobytes()
    monkeypatch.setattr(change.base.cite.boxes,"read",image)
    def features(batch):
        for raw in batch:
            n = raw[0,0,0]
            yield np.stack([np.ones((3,4)),np.full((3,4),n,dtype=float)],axis=-1)
    observed = []
    def probe(patches, box):
        observed.append([round(x[0,0,1]/x[0,0,0]) for x in patches])
        return dict(now=.2,prior=[.1]*5)
    monkeypatch.setattr(change,"measure",probe)
    inputs = deepcopy(frames)
    saved=change.infer(tmp_path,frames,change.selection(frames),features)
    assert saved["count"]==10 and list(saved["scores"])==["5","6","8","9"]
    assert observed==[list(range(i-5,i+1)) for i in (5,6,8,9)]
    assert frames==inputs


def test_filters_only_supplements_and_cannot_move_the_original():
    box=[0,0,.1,.1]
    old=dict(original=box, supported=box,box=None)
    for passed in (True,False):
        assert all(b==box for b in score.positions(old,passed).values())
    extra=dict(original=None, supported=box,box=box)
    assert score.positions(extra,False)["combined"] is None
    assert score.positions(extra,True)["combined"]==box
    assert score.positions(dict(extra,supported=None),True)["combined"] is None
    with pytest.raises(ValueError):
        score.positions(dict(old,supported=None),True)
