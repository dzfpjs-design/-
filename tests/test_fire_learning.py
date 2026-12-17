"""Event-disjoint, additive review ranking. No cloud or raw media access."""
import json
from hashlib import sha256

import pytest

from generic_agents.fire_learning import predict, train


PINS = ['a'*64, 'b'*64]


def _frame(index=1, *, smoke=True, split='train', **fields):
    token = f'private-event-{index}-{split}-{smoke}'
    return {**dict(smoke_probability=.35 if smoke else .04, secondary_score=.88 if smoke else .05,
                   box=[.15, .20, .25, .30], secondary_box=[.16, .22, .25, .29],
                   follow_up=False, support_count=0, threshold=.5, models=PINS,
                   frame_sha256=sha256(token.encode()).hexdigest(), positive=smoke,
                   group=token, split=split), **fields}


def _data():
    return [_frame(i, smoke=y, split=split) for split in ('train', 'holdout')
            for y in (True, False) for i in range(2)]


def test_training_gain_uses_group_counts_and_retains_no_identifiers():
    data = _data()
    result = train(data)
    saved = json.dumps(result, allow_nan=False)
    assert 'private-event' not in saved and not any(x['frame_sha256'] in saved for x in data)
    assert json.loads(saved)==result
    assert result['recommended']
    report = result['report']
    assert [report[k] for k in ('train_positive','train_negative','holdout_positive','holdout_negative',
                               'baseline_hits','candidate_hits','baseline_false','candidate_false')] == [2,2,2,2,0,2,0,0]
    model = json.loads(saved)['model']
    assert predict(model, _frame())['follow_up']
    assert not predict(model, _frame(smoke=False))['follow_up']
    assert not predict(model, _frame(smoke_probability=.5))['follow_up']
    assert not predict(model, _frame(follow_up=True))['follow_up']
    assert not predict(model, _frame(box=[0.,0.,1.,1.]))['follow_up']
    assert not predict(model, _frame(box=None,secondary_box=None))['follow_up']
    assert not predict(model, _frame(secondary_box=[.4,.4,.45,.6]))['follow_up']


def test_no_gain_even_when_already_detected_incidents_have_extra_frames():
    data = _data()
    for i,r in enumerate(data[4:6]):
        data.append(dict(r, follow_up=True,frame_sha256=sha256(bytes([i])).hexdigest()))
    result = train(data)
    assert not result['recommended']
    assert result['report']['candidate_hits']==result['report']['baseline_hits']==2
    assert result['report']['added_true_frames']==2


def test_false_positive_blocks_even_within_existing_false_incident():
    original = _data()
    model = train(original)['model']
    for already in (False,True):
        data = _data()
        wrong = data[-1]
        wrong.update(smoke_probability=.35,secondary_score=.88)
        if already:
            data.append(dict(wrong,smoke_probability=.9, frame_sha256='f'*64))
        result = train(reversed(data))
        assert result['model']==model  # changes to holdout do not influence fitting
        assert result['report']['candidate_hits']==2 and result['report']['added_false_frames']==1
        assert result['report']['candidate_false']==1
        assert not result['recommended']


@pytest.mark.parametrize('change', [
    {'smoke_probability':float('nan')}, {'secondary_score':float('inf')}, {'secondary_score':None},
    {'threshold':.4}, {'follow_up':1}, {'models':list(reversed(PINS))},
    {'positive':None}, {'positive':1}, {'group':''}, {'split':'test'},
    {'support_count':True}, {'box':[.1,.2,.1,.4]}, {'secondary_box':[0.,0.,.1,.2,.3]},
    {'frame_sha256':'invalid'}])
def test_invalid_observations_are_not_coerced(change):
    data = _data()
    data[-1].update(change)
    with pytest.raises(ValueError):
        train(data)


def test_independent_events_and_images():
    data = _data()
    with pytest.raises(ValueError,match='至少'):
        train(data[:-1])
    with pytest.raises(ValueError,match='重复画面'):
        train(data + [dict(data[0],group='other')])
    with pytest.raises(ValueError,match='同时'):
        train(data + [dict(data[0],split='holdout',frame_sha256='1'*64)])
    with pytest.raises(ValueError,match='不一致'):
        train(data + [dict(data[0],positive=False,frame_sha256='1'*64)])


def test_prediction_rejects_unknown_versions_or_broken_parameters():
    model=train(_data())['model']
    for change in ({'models':list(reversed(PINS))},{'threshold':.9},{'smoke_probability':True}):
        with pytest.raises(ValueError):
            predict(model,_frame(**change))
    for change in ({'version':2},{'cut':.1},{'intercept':float('nan')},
                   {'scale':[0]*12},{'weights':[]},{'center':None}):
        with pytest.raises(ValueError):
            predict(dict(model,**change),_frame())
