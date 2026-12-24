"""Numerical and ordering controls. These cases do not stand in for the archive."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

np=pytest.importorskip("numpy")
pytest.importorskip("cv2")
from scripts import fire_subspace as space, fire_subspace_replay as replay
from scripts import fire_subspace_rank as ranking, fire_subspace_score as score


def observation(i, camera="a", size=(180, 120)):
    return SimpleNamespace(sha=str(i), camera=camera, stamp=i*60, size=size)


def test_repeated_or_moved_camera_and_long_gaps_reset_without_using_prior():
    for item in (observation(3,"b"), observation(3,size=(80,60)),observation(5),
                 observation(1), observation(2)):
        history=space.History()
        for n in range(3):
            history.observe(observation(n))
        res=history.observe(item)
        assert res["history"]==[] and res["state"]=="history"
    history=space.History()
    for n in range(3):
        history.observe(observation(n))
    item=observation(3)
    item.sha="0"
    assert not history.observe(item)["history"]


def test_unstable_exposure_is_unavailable_and_nearest_never_fits(monkeypatch):
    history=space.History()
    for i in range(5):
        history.observe(observation(i))
    monkeypatch.setattr(space,"aligned",lambda past,now:list(range(4)))
    res=history.observe(observation(5))
    assert not res["outputs"] and res["registered"]==4 and res["state"]=="unstable"
    # Only the nearest image changes. Including it would introduce a temporal mode.
    refs=[np.full((512,768),v,dtype=np.uint8) for v in (240,26,26,26,26)]
    true=space.coefficients
    def check(frames,now,rank):
        assert len(frames)==4 and all(f is not refs[0] for f in frames)
        return true(frames,now,rank)
    monkeypatch.setattr(space,"coefficients",check)
    current=SimpleNamespace(gray=refs[-1],small=refs[-1][::2,::2],
                            color=np.zeros((256,384,3),np.uint8))
    result=space.proposals(current,refs,2)
    assert result["rank"]==0
    assert true(refs[1:-1]+[refs[0]],current.gray,2)[2]==1


def test_robust_background_predicts_a_shared_gradient_without_absorbing_a_new_patch():
    base=np.full((512,768),120.)
    direction=np.tile(np.linspace(-1,1,768),(512,1))
    past=[np.uint8(base+change*direction) for change in (-12,-6,6,12)]
    now=np.uint8(base+9*direction)
    now[170:202,360:394]+=60
    def residual(rank):
        w,b,_=space.coefficients(past,now,rank)
        return now-(np.tensordot(w,np.array(past),axes=1)+b)
    simple,adaptive=residual(0),residual(2)
    assert np.median(np.abs(adaptive))<np.median(np.abs(simple))/2
    assert adaptive[180,375]>50


def test_sequence_emits_online_and_does_not_rewrite_when_later_frames_arrive():
    rng=np.random.default_rng(22)
    source=rng.integers(20,175,(512,768,3),dtype=np.uint8)
    history=space.History()
    records=[]
    for i in range(8):
        image=source.copy()
        image[200:225,280:305]+=i*9
        ok, jpeg=space.cv2.imencode(".jpg",image)
        assert ok
        raw=jpeg.tobytes()
        frame=space.photo(raw,dict(digest=replay.digest(raw), group="scene", stamp=60*i))
        records.append(history.observe(frame))
        if i==5:
            frozen=deepcopy(records[-1])
    assert records[5]==frozen and frozen["state"]=="available"
    assert frozen["history"]==[r["key"] for r in records[:5]]
    assert all(len(p["features"])==ranking.WIDTH for p in frozen["outputs"]["adaptive"]["choices"])
    assert frozen["outputs"]["adaptive"]["choices"]


def test_checkpoint_does_not_accept_corruption_or_mismatched_history(tmp_path):
    from scripts.fire_onset import serialize
    rows=[dict(digest=str(i),stamp=i) for i in range(3)]
    records=[dict(key=str(i),stamp=i,history=[str(n) for n in range(i)],state="history",
                  registered=0,outputs={}) for i in range(3)]
    path=tmp_path/"frame.z"
    data=replay.zlib.compress(serialize(dict(batch="a",rows=records)))
    path.write_bytes(data)
    pin=replay.digest(data)
    assert replay.recover(path,pin,"a",rows,0)==records
    with pytest.raises(ValueError):
        replay.recover(path,pin,"b",rows,0)
    records[2]["history"]=["1","0"]
    with pytest.raises(ValueError):
        replay.validate(records,rows,0)
    path.write_bytes(data[:-4])
    with pytest.raises(ValueError):
        replay.recover(path,pin,"a",rows,0)


def test_limit_ties_are_not_prompts():
    bounds=ranking.limits([.6,.6,.4,.2])
    assert bounds==dict(strict=.6,review=.6)
    assert not any(score.temporal(dict(adaptive={"box":[1],"score":.6},mean=None),
                                  {m:bounds for m in ranking.METHODS}).values())
    with pytest.raises(ValueError):
        ranking.limits([float("nan"),.7])


def test_tree_uses_numerical_splits_and_rejects_cycles():
    data=np.zeros((3,ranking.WIDTH))
    data[1,0]=2.
    m=dict(base=.2,trees=[[[0,1.,1,2],[.1],[-.2]]])
    assert ranking.predict(m,data)==pytest.approx([.3,0.,.3])
    m["trees"][0][0][2]=0
    with pytest.raises(ValueError):
        ranking.predict(m,data)


def test_premature_response_is_a_loss_even_if_position_at_first_smoke_is_right():
    box=[.2,.3,.4,.5]
    human=dict(L=120,R=180)
    direct=score.outcome([60,120,180],[None,None,box],human,[box])
    early=score.outcome([60,120,180],[box,None,box],human,[box])
    assert direct["first_located_within_minute"] and early["prior"] and early["located"]
    assert not early["first_located"] and not early["first_located_within_minute"]
    longer=score.outcome([60,120,180],[None,None,box],dict(L=60,R=180),[box])
    assert longer["first_located"] and not longer["first_located_within_minute"]


def test_only_spatial_support_can_supplement_and_original_is_preserved():
    a,b=[.1,.2,.3,.4],[.5,.6,.7,.8]
    weak=dict(box=a,score=.3)
    bounds={k:{"strict":.25} for k in ranking.METHODS}
    r=dict(adaptive=dict(box=a,score=.4),mean=None)
    vote=dict(temporal=dict(box=None,response=False))
    assert score.alternatives(vote,weak,r,bounds)["supported"]==a
    assert not score.alternatives(vote,dict(box=b,score=.3),r,bounds)["supported"]
    assert not score.alternatives(vote,dict(box=a,score=.15),r,bounds)["supported"]
    vote["temporal"]=dict(box=b,response=True)
    assert all(x==b for x in score.alternatives(vote,weak,r,bounds).values())
