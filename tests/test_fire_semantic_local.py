"""No video, weights or operational credentials are required."""
import pytest

from scripts import fire_semantic_local as local, fire_semantic_local_score as details
from scripts import fire_semantic_transfer as transfer
from scripts.fire_semantic_inputs import digest,store

BOX = [.2,.3,.4,.5]


def test_crop_keeps_small_proposal_near_lower_right_corner():
    for scale in (4,10):
        left,top,right,bottom = local.window([.97,.98,1.,1.],1200,700,scale)
        assert (right,bottom)==(1200,700)
        assert right-left==bottom-top and right-left>=64
    with pytest.raises(ValueError):
        local.window([0,0,2,2],1200,700,4)


def test_negative_training_windows_are_deterministic_and_do_not_come_from_evaluation():
    inputs = [dict(box=BOX,digest='a',file='x'),dict(box=None,digest='b',file='y')]
    a,b = local.sample(inputs)
    assert [a,b]==local.sample(inputs[::-1])
    assert a['smoke'] and not b['smoke'] and a['crop']==BOX
    assert b['crop'][2]-b['crop'][0]==pytest.approx(.2)
    with pytest.raises(ValueError):
        local.sample(inputs+inputs)


def test_fit_gives_equal_class_weight_and_checks_invalid_features():
    np = pytest.importorskip('numpy')
    x = np.array([[2.,2.],[0.,0.],[0.,0.],[0.,0.]])
    y = [True,False,False,False]
    w,b = local.fit(x,y)
    assert x[0]@w+b>0 and b<0 and np.array([1.,1.])@w+b==pytest.approx(0.)
    with pytest.raises(ValueError):
        local.fit(x,[True]*4)
    x[0,0] = np.nan
    with pytest.raises(ValueError):
        local.fit(x,y)


def test_hard_negatives_require_confirmed_different_sites_and_a_proposal():
    req = {k:dict(crop=BOX if k!='d' else None,sha=k) for k in 'abcd'}
    rows = [dict(id=k) for k in req]
    records = [dict(site=s,sha256=k,truth=0,published_split='val' if k=='b' else 'train',
                    label_basis='publisher_confirmed_no_smoke_v2_false_positive')
               for s,k in zip('abba','abcd',strict=True)]
    assert transfer.split(records,req,rows)==({'a'},{'b'})
    records[0]['truth'] = None
    with pytest.raises(ValueError):
        transfer.split(records,req,rows)


def test_estimate_candidate_limit_excludes_unlabelled_and_preserves_detector_misses():
    cases = {k:[dict(id=k,primary=.3,secondary=0.,temporal=False,onset=0)] for k in 'abc'}
    meta = {k:dict(refs=[BOX] if k!='b' else []) for k in cases}
    req = {k:dict(crop=BOX if k!='c' else None) for k in cases}
    values = {k:dict(positive=k!='c') for k in cases}
    result = details.opportunities(cases,req,meta,values)
    assert (result['labelled'],result['proposals'],result['aligned'])==(2,1,1)
    assert result['temporal']==dict(pending=1,recoverable=1,added=1,correct=1)


@pytest.mark.parametrize('bad',['order','head','nan','policy','missing','valid'])
def test_cannot_exchange_fitted_models_and_results(tmp_path,bad):
    folder = tmp_path/'local'
    folder.mkdir()
    policy = dict(local.RULE,cutoff=1. if bad=='policy' else 0.)
    plan = store(folder/'plan.json',dict(source=local.SOURCE,policy=policy,
        model=local.probe.MODEL,revision=local.probe.REVISION,files=local.probe.FILES,
        input=local.probe.INPUT,code=digest(local.Path(local.__file__).read_bytes()),
        versions=[],device='cpu'))
    head = store(folder/'head.json',dict(plan=plan,weights=[1.]*1536,bias=.1))
    data = dict(head=head if bad!='head' else 'x', scores={'z' if bad=='order' else 'a':.2})
    file = folder/'00000.json'
    pin = store(file,data)
    if bad=='nan':
        file.write_bytes(file.read_bytes().replace(b'0.2',b'NaN'))
        pin = digest(file.read_bytes())
    seal = store(folder/'index.json',dict(head=head,plan=plan,files={} if bad=='missing' else {file.name:pin}))
    req = dict(a=dict(crop=BOX),b=dict(crop=None))
    if bad=='valid':
        result,_,_ = details.sealed(tmp_path,req,seal)
        assert result['a']['positive'] and result['b']==dict(positive=False,value=None)
    else:
        with pytest.raises(ValueError):
            details.sealed(tmp_path,req,seal)
