"""Strict support is an evaluation label only. The runtime detector is unchanged."""
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from scripts import fire_night_support as study


PLAN = '3f5c45f9d690d7dbc970cc4c393c9a3f0bbd6ba2f51a3bad73d4f98f7d508c27'
REPORT = 'c1a31f0ae96e37eb542ec8aef330ada18f5fe895df997033c756f405eceae5a1'


def test_exact_reference_is_distinct_from_an_additional_incident():
    active = {(1,1)}
    # A long reference object already touches a primary alert. Its other end
    # is a real supported cell but cannot contribute an extra object.
    labels = {(1,1), (2,1), (3,1), (8,8)}
    spots = {p:(1.,p) for p in ((3,1),(8,8),(9,9))}
    rows = study.training_samples(spots,labels,active)
    assert rows == [((3,1),1,0), ((8,8),1,1), ((9,9),0,0)]


def test_queue_uses_only_available_slots_and_preserves_spatial_exclusions():
    active = {(0,0)}
    prior = [(6,6),(9,9)]
    scores = {p:dict(support=s,classic=s) for p,s in [
        ((1,1),1.),((4,4),.9),((3,3),.8),((7,7),.7),((10,10),.6)]}
    assert study.choose(scores,active,prior,.75)==[(4,4),(7,7)]
    assert study.choose({},active,prior,.75)==prior
    assert not study.choose(scores,active,prior,.75,night=False)
    assert not study.choose(scores,active,[],.75)
    with pytest.raises(ValueError):
        study.choose(scores,active,prior,1.01)


def test_training_rejects_future_same_or_unknown_day_before_touching_grids():
    trained = {s[0]:None for s in study.DEV}
    for invalid in (study.DEV[-1][0],study.DEV[1][0]):
        with pytest.raises(ValueError):
            study.freeze_training(trained,invalid)
    with pytest.raises(ValueError):
        study.freeze_training({**trained,'2019-12-01':None},study.LATER[0][0])
    plan = dict(model=dict(dates=list(trained)))
    study.validate_later(study.LATER[0],plan)
    for unknown in (study.DEV[0],study.audit.VIIRS,(*study.LATER[0][:-1],'0000')):
        with pytest.raises(ValueError):
            study.validate_later(unknown,plan)


def test_tampered_freeze_is_rejected_before_replay(tmp_path):
    original = study.encode(dict(protocol='other'))
    (tmp_path/'plan.json').write_bytes(original)
    with pytest.raises(ValueError,match='hash'):
        study.evaluate((),tmp_path,PLAN)
    with pytest.raises(ValueError,match='drift'):
        study.load_plan(tmp_path,sha256(original).hexdigest())


def test_daily_weights_and_both_support_targets():
    pytest.importorskip('numpy')
    rows = [([1.],1,1),([.3],1,0),([0.],0,0)]
    other = [([.9],1,1),([.3],1,0),([.2],0,0)]
    model = study.fit({'d1':rows,'d2':other*3})
    assert model['candidates']==12 and model['support']==8 and model['novel']==4
    assert model['mean']==pytest.approx([.45])
    pool = {(0,0):(.4,[0.]),(5,5):(.2,[1.])}
    scores = study.combine(pool,model)
    assert scores[5,5]['support']>scores[0,0]['support']
    for bad in ([], rows[:1], rows+[([float('nan')],0,0)],rows+[([.4],0,1)]):
        with pytest.raises(ValueError):
            study.fit({'d1':bad})


def test_cloud_unknown_is_not_clear():
    from types import SimpleNamespace
    base = SimpleNamespace(coordinates=lambda *p:p)
    cloud = lambda x,y: {0:None,1:80,2:100}[x]
    counts = study.quality_power([(0,1),(1,1),(2,1)],{(2,1):True},base,cloud)
    assert counts==dict(cloud_unknown=1,cloudy=2,cloudy_unconfirmed=1)


@pytest.mark.skipif(not os.getenv('GA_FIRE_NIGHT_SUPPORT'),reason='Local historical archives only')
def test_frozen_comparison_and_regression_day():
    pytest.importorskip('numpy')
    satellite = Path(os.environ['GA_FIRE_NIGHT_SUPPORT'])
    root = satellite/'夜间同格支持-1218'/'run'
    plan = study.load_plan(root,PLAN)
    assert all(r['trained_through']<r['day'] for r in plan['walk'])
    summary = json.loads((root/'summary.json').read_bytes())
    assert sha256(study.encode(summary)).hexdigest()==REPORT
    rows = []
    for spec in study.LATER:
        day = spec[0]
        row = json.loads((root/(day+'.json')).read_bytes())
        assert sha256(study.encode(row)).hexdigest()==summary['reports'][day]
        assert row['metrics']['prior']['budget']==row['metrics']['candidate']['budget']
        rows.append(row)
    assert study.summarize(rows)==summary['metrics']
    prior,candidate = (summary['metrics'][k] for k in ('prior','candidate'))
    assert (prior['budget'],prior['exact'],candidate['exact'])==(178,97,102)
    assert prior['combined']==candidate['combined']==165
    assert candidate['gained']==candidate['lost']==14
    assert candidate['weak_clear']==13 and prior['weak_clear']==17
    # Recompute the strongest negative result, without retraining or downloads.
    worst = min(rows,key=lambda r:r['metrics']['candidate']['combined']-r['metrics']['prior']['combined'])
    spec, = [s for s in study.LATER if s[0]==worst['day']]
    actual = study.replay(study.paths_at(satellite),spec,plan)
    assert study.encode(actual)==study.encode(worst)
