"""Actual AHI radiances in a controlled overlap with a hypothetical registered heat source."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from generic_agents.fire_fusion import project,relate,combine
from generic_agents.fire_thermal import assess_series,ThermalSample,FixedHeatSource,attributes
from scripts import fire_thermal_replay as archive


@pytest.mark.parametrize('day,env',[(True,'HIMAWARI_DAY_DIRECTORY'),(False,'HIMAWARI_SAMPLE_DIRECTORY')])
def test_hsd_fixed_overlap_does_not_cancel_evidence(day,env):
    if not os.getenv(env):
        pytest.skip('Needs original ten-band files for this region')
    path=Path(os.environ[env])
    first=archive.replay_region(path,day=day)['first_persistent']
    _,x,y=first
    slots=archive.DAY_SLOTS if day else archive.archive.SLOTS
    create=archive._day_source if day else archive.archive.source
    box=archive.DAY_BOX if day else archive.archive.BOX
    base,scans,_,missing=archive._cell_inputs(path,box,create,slots,False)
    assert not missing
    lat,lon,radius=archive._geometry(base,x,y)
    sequence=[ThermalSample('Himawari-8',(x,y),when[y][0],when[y][1],lat,lon,radius,grid,
                            satellite_longitude=base.projection[0]) for when,grid in scans.values()]
    initial=assess_series(sequence)
    overlap=assess_series(sequence,fixed_sources=[FixedHeatSource(lat,lon,0)])
    assert len(initial)==len(overlap)==5
    assert initial[2]['persistent']
    for s,raw,item in zip(sequence,initial,overlap,strict=True):
        facts=project('thermal_anomaly',attributes(item),s.observed_at)
        assert facts['kind']=='gap' and not item['persistent'] and item['consecutive']==0
        assert item['anomaly'] is None and (facts.get('fixed_review') is True)==(raw['anomaly'] is True)
        if raw['quality']=='possibly_obscured':
            assert item['quality']==raw['quality']
        if raw['anomaly']:
            reading=dict(context=facts,observed_at=item['observed_at'])
            relate(reading,dict(lat=lat,lon=lon),SimpleNamespace(created_at=s.observed_at))
            assert reading.get('context_alert') and not reading.get('persistent')
            fusion=combine([reading],[],None,has_location=True)
            assert not fusion['sources'] and any('固定热源' in text for text in fusion['reasons'])
