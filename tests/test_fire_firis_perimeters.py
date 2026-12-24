"""Historical perimeter matching is independent of camera and model output."""
from dataclasses import replace
from datetime import datetime, timezone
import os
from pathlib import Path

import pytest

from scripts import fire_firis_perimeters as firis

geometry = pytest.importorskip("shapely.geometry")
AT = datetime(2026,10,7,0,30,tzinfo=timezone.utc)  # Oct 6 in California.


def perimeter():
    polygon = geometry.Polygon(
        [(-121,32),(-120,32),(-120,33),(-121,33)],
        [[(-120.8,32.2),(-120.8,32.5),(-120.5,32.5),(-120.5,32.2)]])
    return firis.Perimeter('FIRIS',1,'a',None,'Hill',AT,polygon)


def test_day_and_clock_keep_earlier_competitors_without_counting_wfigs():
    item = perimeter()
    before = replace(item,time=AT.replace(day=6,hour=20),name='Other',object_id=2,global_id='b')
    after = replace(item,time=AT.replace(hour=7),object_id=3)
    report = firis.match([item,after,replace(item,source='WFIGS'),before],
                         name=' Hill FIRE ',reported=AT.timestamp()-10.125,
                         initial=(-120.1,32.4),mapped=(-120.75,32.25))
    assert report['in_period'] and report['day']=='2026-10-06'
    other,hit = report['candidates']
    assert other['delta_seconds']<0 and not other['same_name'] and other['global_id']=='b'
    assert hit['delta_seconds']==10.125 and hit['same_name'] and hit['object_id']==1
    assert hit['initial']=='inside' and hit['mapped']=='outside'


def test_boundary_hole_and_missing_point_never_mean_inside():
    item = perimeter()
    area = geometry.MultiPolygon([item.geometry, geometry.box(-119,32,-118,33)])
    a,b = firis.match([replace(item,geometry=area,name=None),
                       replace(item,geometry=geometry.MultiPolygon([item.geometry,item.geometry]))],
                      name=None,reported=AT.timestamp(),initial=(-120.5,32.4),
                      mapped=(-121,32.4))['candidates']
    assert a['initial']==a['mapped']=='boundary' and not a['same_name']
    assert b['initial']==b['mapped']=='unknown' and not b['geometry_valid']
    entry, = firis.match([replace(item,geometry=area)],name='',reported=AT.timestamp(),
                         initial=None,mapped=(-118.5,32.1))['candidates']
    assert entry['initial']=='unknown' and entry['mapped']=='inside'
    with pytest.raises(ValueError):
        firis.match([item],name='',reported=AT.timestamp(),initial=(33,-121),mapped=None)


def test_corrupt_or_incomplete_snapshots_do_not_replace_existing_files(tmp_path,monkeypatch):
    folder = tmp_path/'records'
    folder.mkdir()
    index = folder/'ids.json'
    index.write_bytes(b'{"objectIdFieldName":"OBJECTID","objectIds":[2]}')
    (folder/'perimeters.geojson').write_bytes(b'{}')
    with pytest.raises(ValueError,match="snapshot"):
        firis.load(folder)
    from io import BytesIO
    def response(url,timeout):
        assert url.startswith(firis.LAYER+'/query?') and 'WFIGS%27' not in url
        result = BytesIO(index.read_bytes())
        result.geturl = lambda: url
        return result
    monkeypatch.setattr(firis,'urlopen',response)
    with pytest.raises(ValueError,match="snapshot"):
        firis.download(tmp_path/'invalid')
    assert not (tmp_path/'invalid').exists()


@pytest.mark.skipif(not os.getenv('GA_FIRE_FIRIS_ROOT'),reason='Requires the public historical snapshot')
def test_public_heat_perimeters_keep_all_ids_and_quarantine_nested_shells():
    rows = firis.load(Path(os.environ['GA_FIRE_FIRIS_ROOT']))
    assert len(rows)==len({r.object_id for r in rows})==59
    assert sum(r.geometry.is_valid for r in rows)==47
    assert {r.source for r in rows}==firis.SOURCES
    found = firis.match(rows,name='PICO',reported=AT.timestamp(),initial=None,mapped=None)
    first,second = found['candidates']
    assert first['object_id']==1497 and first['same_name'] and first['geometry_valid']
    assert second['object_id']==1498 and not second['same_name'] and second['geometry_valid']
