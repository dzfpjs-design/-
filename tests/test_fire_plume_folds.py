"""Protect event isolation, same-view references, first alerts and frozen feature files."""
from datetime import date
import os
import subprocess

import pytest

from scripts import fire_plume_folds as fit, fire_plume_pairs as pairs, fire_plume_compare as experiment


def test_hold_out_sites_linked_by_incident_or_capture_day():
    records = {'a':(1,'a','fire'),'b':(2,'b','fire'),'c':(1,'c',None),'d':(3,'d',None)}
    with pytest.raises(ValueError,match='Unmapped'):
        pairs.reserve(records,[])
    blocked = pairs.reserve(records,['fire'])
    assert blocked['a']==['a','b','c']
    assert blocked['b']==['a','b'] and blocked['c']==['a','c']
    blocked['e'] = blocked['a']
    triples = [{'site':s} for s in 'abcdad']
    keys,models = fit.folds(dict(triples=triples,blocked=blocked))
    assert keys['a']==keys['e'] and keys['a']!=keys['b']
    assert models[keys['a']]['indices']==[3,5]
    assert models[keys['d']]['indices']==[0,1,2,4]
    with pytest.raises(ValueError,match='No disjoint'):
        fit.folds(dict(triples=triples,blocked={'a':list('abcd')}))


def test_calendar_exclusion_at_both_edges_and_across_months():
    day = date(2020,3,1).toordinal()
    dates = ['20200226','20200227','20200229','20200301','20200304','20200305']
    rows = [dict(group=d+'_FIRE-pi-n',split='train',target=True,event=d) for d in dates]
    assert list(pairs.retained(rows,[day]))==[rows[i]['group'] for i in (0,5)]
    assert not pairs.retained([dict(rows[0],target=False)],[day])
    for key,value in (('event','20200309'),('split','val'),('split','test')):
        with pytest.raises(ValueError,match='Unexpected training origin'):
            pairs.retained([dict(rows[2],**{key:value})],[day])


def test_history_is_nearest_valid_past_crop_only():
    key = 'camera/a/4/0'
    crop = [.4,.4,.5,.5]
    stamps = {'camera/a/'+str(i):('a',t) for i,t in enumerate([19,20,138,139,140])}
    names = [key+'|camera/a/'+str(i) for i in range(4)]
    prior = dict(history={key:names[:3]},recent={key:True},requests={k:dict(crop=crop) for k in names})
    assert fit.reference(key,crop,prior,stamps)==names[2]
    assert fit.reference('absent',crop,prior,stamps) is None
    prior['history'][key] = names[:2]
    assert fit.reference(key,crop,prior,stamps)==names[1]
    prior['history'][key] = names[:1]
    with pytest.raises(ValueError,match='coverage drift'):
        fit.reference(key,crop,prior,stamps)
    prior['recent'][key] = False
    assert fit.reference(key,crop,prior,stamps) is None
    with pytest.raises(ValueError,match='ineligible'):
        fit.reference(key,[],prior,stamps)
    for value in [('b',19),('a',139),('a',141),('a',-41)]:
        stamps['camera/a/0'] = value
        with pytest.raises(ValueError,match='ineligible'):
            fit.reference(key,crop,prior,stamps)


def test_early_alert_can_lose_a_previously_correct_event():
    def report(x,y):
        return dict(events={'x':dict(common=True,common_located=x),'y':dict(common=True,common_located=y)},
                    views={'v':dict(short=True,early=y,aligned=True)})
    results = dict(existing=report(True,False),early=report(False,True))
    ceilings = {k:dict(existing=v,opportunities=dict(merged=True,local=v))
                for k,v in [('x',True),('y',False)]}
    missed,rows = experiment.compare(results,ceilings)
    assert missed==['y'] and rows['early']['recovered']==['y']
    assert rows['early']['events']==dict(gained=['y'],lost=['x'])
    results['early']['events']['y']['common'] = False
    with pytest.raises(ValueError,match='eligibility'):
        experiment.compare(results,ceilings)


@pytest.mark.skipif(not os.getenv('GA_SMOKE_PYTHON'),reason='Requires local smoke model environment')
def test_isolated_training_and_tamper_detection(tmp_path):
    subprocess.run([os.environ['GA_SMOKE_PYTHON'],'-B','-c',"""
from pathlib import Path
import numpy as np
import sys
from scripts import fire_plume_folds as fit, fire_plume_vectors as vectors, fire_plume_pairs as pairs
assert pairs.station('20200701_name_FIRE-pi-n')==pairs.station('20200701_name_FIRE_pi-n')=='pi'
pos,mid,old=np.eye(3)
z={f'train/002/{i}':v for i,v in enumerate((pos,mid,old))}
for name,x,y in fit.matrices([2],np.stack([pos,old]),[True,False],z):
    w,b=fit.local.fit(x,y)
    assert ((x@w+b>0)==y).all()
    if name=='difference':
        assert (x==np.stack([pos-mid,mid-old])).all()
path=Path(sys.argv[1])/'features.npy'
x=np.eye(2,1536)
np.save(path,x,allow_pickle=False)
pin=fit.digest(path.read_bytes())
assert (vectors.verified(path,pin,['a','b'])==x).all()
for corrupt in (np.zeros_like(x),np.full_like(x,np.nan),np.eye(2,128),x.astype('float32')):
    np.save(path,corrupt,allow_pickle=False)
    for token in (pin,fit.digest(path.read_bytes())):
        try:
            vectors.verified(path,token,['a','b'])
        except ValueError:
            continue
        raise AssertionError('accepted corrupted input')
""",str(tmp_path)],check=True)
