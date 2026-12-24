"""Offline map comparisons never select a fire or change blind-test eligibility."""
from collections import defaultdict
from datetime import datetime, timezone
import os
from pathlib import Path

import pytest

from scripts import fire_perimeter_evidence as evidence
from scripts.fire_firis_perimeters import Perimeter


def test_same_day_competitors_include_boundary_and_keep_missing_coordinates():
    geometry = pytest.importorskip('shapely.geometry')
    stamp = datetime(2026,10,7,1,tzinfo=timezone.utc)
    area = Perimeter('FIRIS',7,'map',None,'East',stamp,geometry.box(-122,32,-121,33))
    def record(lon, mapped, hours=0):
        return dict(attributes=dict(FireDiscoveryDateTime=int(stamp.timestamp()+hours*3600)*1000,
                                    InitialLongitude=lon,InitialLatitude=32.5),
                    geometry=None if mapped is None else dict(x=mapped,y=32.5))
    nearby,missing = evidence.competitors([area],dict(
        earlier=record(-121.5,-121.2,-5),edge=record(-120,-122),partial=record(None,-121.7),
        missing=record(-120,None),outside=record(-119,-119),tomorrow=record(-121.5,-121.5,6)))
    assert nearby=={7:{'earlier','edge','partial'}}
    assert missing=={'2026-10-06':2}


BASE = dict(object_id=7,same_name=True,geometry_valid=True,delta_seconds=0,
            initial='inside',mapped='inside')
STATE = dict(id='state',relation='inside',same_name=True,delta_seconds=0)


def test_competing_maps_and_registrations_are_not_discarded():
    polygons = [BASE,dict(BASE,object_id=8,same_name=False,initial='outside'),
                dict(BASE,object_id=9,same_name=False,initial='outside',mapped='outside')]
    nearby = defaultdict(set,{7:{'candidate','other','another'},8:{'candidate'}})
    links = evidence.combine('candidate',polygons,[{7:STATE,8:dict(STATE,relation='outside'),
                               9:dict(STATE,relation='boundary')}],nearby)
    assert [v['object_id'] for v in links]==[7,8,9]
    assert links[0]['others']==['another','other']
    assert not links[1]['three_points'] and not links[2]['three_points']
    clean, = evidence.combine('candidate',[BASE],[{7:STATE}],defaultdict(set))
    assert clean['three_points'] and clean['state']==[STATE]


@pytest.mark.parametrize('changes,states',[
    (dict(mapped='outside'),[STATE]), (dict(initial='boundary'),[STATE]),
    (dict(initial='unknown'),[STATE]), (dict(geometry_valid=False),[STATE]),
    (dict(delta_seconds=-.001),[STATE]), ({},[dict(STATE,delta_seconds=-.001)]),
    ({},[dict(STATE,same_name=False)]), ({},[dict(STATE,relation='boundary')]),
    ({},[STATE,dict(STATE,id='second')]), ({},[]),
])
def test_disagreements_are_retained_but_not_corroborated(changes,states):
    result, = evidence.combine('candidate',[dict(BASE,**changes)],
                               [{7:s} for s in states],defaultdict(set))
    assert result['state']==states and not result['three_points']


@pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_FIRIS_ROOT','GA_FIRE_BACKDROP_ROOT')),
                    reason='Requires both pinned historical metadata archives')
def test_pinned_registrations_and_perimeters_remain_separate_from_fires():
    pytest.importorskip('shapely.geometry')
    pytest.importorskip('pyproj')
    result = evidence.build(Path(os.environ['GA_FIRE_BACKDROP_ROOT']),Path(os.environ['GA_FIRE_FIRIS_ROOT']))
    stats = result['summary']
    assert stats['registrations']==len(result['records'])==177 and stats['groups']==39
    assert (stats['polygons'],stats['invalid'])==(59,12)
    assert (stats['in_period'],stats['with_same_day'])==(174,93)
    assert (stats['related'],stats['related_groups'],stats['three_points'])==(3,2,0)
    assert not any(result[k] for k in ('field_evidence','training','acceptance','additional_qualified_fires'))
    links = [p for r in result['records'].values() for p in r['links']]
    assert {1497,1498}<={p['object_id'] for p in links if p['same_name']}
    assert all(p['source'] not in ('NIFC','WFIGS') for p in links)
    state_inside = [p for p in links if any(s['relation']=='inside' for s in p['state'])]
    assert len(state_inside)==2
    assert all(p['same_name'] and p['initial']==p['mapped']=='outside' and not p['three_points']
               for p in state_inside)
