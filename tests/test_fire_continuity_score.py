"""No recordings, trained models, credentials, hardware or stateful services required."""

import pytest

pytest.importorskip('numpy')
pytest.importorskip('cv2')
from scripts import fire_continuity_score as score, fire_continuity_controls as controls
from scripts.fire_feature_maps import seal

LEFT = [.1,.2,.15,.25]
RIGHT = [.65,.5,.7,.55]


def test_all_original_positions_stay_and_only_distinct_local_proposals_can_append():
    base = [dict(score=.7,box=LEFT)]
    for candidate in (LEFT, [.15,.2,.17,.25], None, [.4,.1,.9,.8]):
        assert score.supplement(base, candidate) == base
    assert score.supplement(base, RIGHT) == [*base,dict(score=0.,box=RIGHT)]
    assert len(base) == 1


def test_workload_cannot_count_an_existing_alarm_as_an_extra():
    rows = [dict(alerted=a, choices={'new':b}) for a,b in
            [(True, LEFT), (False, None), (False, LEFT), (True, None)]]
    assert score.workload(rows)['new'] == dict(frames=4, shown=2, base=2, extra=1)


def test_primary_alignment_requires_exact_replay():
    item = dict(meta=dict(id='a'), alerted=False, choices={'new':LEFT})
    with pytest.raises(ValueError, match='Baseline'):
        score.comparisons([item],{'a':score.single(LEFT)})
    with pytest.raises(ValueError, match='Different'):
        score.comparisons([item],{'a':[], 'b':[]})
    with pytest.raises(ValueError, match='Baseline'):
        score.comparisons([item,item],{'a':[]})


def test_repeated_requires_compatible_real_predecessor_and_current_target(monkeypatch):
    history = []
    def choose(options, weights, prior):
        history.append(prior)
        return dict(refined=LEFT,ranked=RIGHT)
    monkeypatch.setattr(score.model,'choose',choose)
    monkeypatch.setattr(score.pc.rule,'stable',lambda a,b,*_:a['group']==b['group'])
    monkeypatch.setattr(score.runtime,'compatible',lambda a,b:b!=b'changed')
    monkeypatch.setattr(score.pc.rule,'choices',lambda views,prior:
                        (None,dict(temporal=LEFT if views else None)))
    records = [('A',b'first'),('A',b'current'),('A',b'changed'),('B',b'next'),('B',b'blank')]
    rows = [(dict(id=n,group=g), [[(.1,None)]] + ([] if n==4 else [[]]), jpg)
            for n,(g,jpg) in enumerate(records)]
    data = {idx:[] for idx in range(5)}
    results = list(score.stream(rows,data,data))
    assert [r['choices']['repeated'] for r in results] == [None,LEFT,None,None,None]
    assert all(r['choices']['agreement'] is None for r in results)
    assert history == [None,LEFT,None,None,LEFT]


def test_from_neither_and_unknown_links_are_not_confused(monkeypatch):
    monkeypatch.setattr(score.runtime,'compatible',lambda *args:True)
    frames = {k:dict(boxes=[LEFT]) for k in ('a','b','c')}
    relations = [dict(a=dict(digest=a,index=0),b=dict(digest=b,index=0),dt=dt,
                      pool='pool',same_plume=True) for a,b,dt in [('a','b',60),('b','c',270)]]
    predictions = {k:score.single(LEFT)+score.single(RIGHT) for k in frames}
    scored = score.score_archive(frames,dict.fromkeys(frames, b'jpg'),relations,
                                 {'primary':dict.fromkeys(frames,[]),'new':predictions})
    assert scored['primary']['pairs']['located_0']==1
    p = scored['new']['pairs']
    assert p['correct']==p['both_from_neither']==p['unverified']==p['outside_same']==1
    assert p['same']==1 and p['lost_both']==0 and p['both_from_one']==0
    assert scored['new']['images']['unmatched']==3


def test_row_checkpoint_survives_restart_and_rejects_substituted_scores(tmp_path):
    path=tmp_path/'001.json'
    raw=controls.checkpoint(path,{'score':.8})
    assert raw==controls.checkpoint(path)
    path.unlink()
    assert controls.checkpoint(path,{'score':.8})==raw
    path.write_text('{"score":0.7}')
    with pytest.raises(ValueError, match='Mismatched'):
        controls.checkpoint(path)
    path.with_suffix('.sha256').unlink()
    with pytest.raises(FileNotFoundError):
        controls.checkpoint(path)


def test_camera_projection_and_timeline_bound_before_reuse():
    views=[[[.01,None] for _ in range(3)] for _ in range(5)]
    record=dict(input=dict(index=0),views=views,spec='method')
    windows=score.pc.batch.run.windows(controls.NATIVE)
    views[1][0]=[.3,LEFT]
    controls.validate(record,dict(index=0),windows,'method')
    with pytest.raises(ValueError,match='Detached'):
        controls.validate(record,dict(index=1),windows,'method')
    views[1][0]=[.3,RIGHT]
    with pytest.raises(ValueError,match='Projection'):
        controls.validate(record,dict(index=0),windows,'method')


@pytest.mark.parametrize('field,value', [('box',RIGHT),('other',None),('primary',.8),
                                          ('alarm',False),('watch','another')])
def test_reference_matches_both_heads_alarm_and_photo(field,value):
    views=[[(.5, LEFT),(.3, RIGHT),(.01,None)]]
    ref=dict(watch='camera',alarm=True,box=LEFT,other=RIGHT,primary=.5,secondary=.3)
    controls.check_baseline(views,'camera',ref,ref)
    with pytest.raises(ValueError):
        controls.check_baseline(views,'camera',ref,dict(ref, **{field:value}))


def test_model_or_source_replacement_blocks_scoring_additional_clips(tmp_path,monkeypatch):
    out=tmp_path/'eval'
    pin=seal(out/'locations.json',dict(code=score.code_pins(),fit='0'*64))
    main=seal(out/'archive.json',dict(locations=pin))
    monkeypatch.setattr(score,'code_pins',lambda:dict(procedure='other'))
    with pytest.raises(ValueError,match='procedure'):
        score.additional(tmp_path,tmp_path,'unread',main)
    (out/'locations.json').write_text('{}')
    with pytest.raises(ValueError,match='Mismatched'):
        score.additional(tmp_path,tmp_path,'unread',main)
