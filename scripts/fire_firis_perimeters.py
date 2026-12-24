"""Historical CAL FIRE heat perimeters. No camera data enters the download.

Run python -m scripts.fire_firis_perimeters NEW_DIRECTORY to reproduce the
snapshot. A map time is not the first visible smoke. Geometry is corroboration
only; never promote a camera or identify an incident from these matches alone.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import UUID
from zoneinfo import ZoneInfo

LAYER = 'https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/CA_Perimeters_NIFC_FIRIS_public_view/FeatureServer/0'
WHERE = ("source IN ('FIRIS','CAL FIRE INTEL FLIGHT DATA','USFS') "
         "AND poly_DateCurrent >= TIMESTAMP '2026-09-23 07:00:00' "
         "AND poly_DateCurrent < TIMESTAMP '2026-12-21 08:00:00'")
FIELDS = 'OBJECTID,GlobalID,type,source,poly_DateCurrent,incident_name,incident_number'
IDS = 'c15ce181ba45d433c2cd6ed81566ffab98bbdc1ee8fcc5f39b269cc069940ac7'
GEOMETRY = '501e50d9308a82c433ebce358776678c0ba3ac83593a98e6f5562d366c759aec'
SOURCES = {'FIRIS', 'CAL FIRE INTEL FLIGHT DATA', 'USFS'}
ZONE = ZoneInfo('America/Los_Angeles')
START, END = date(2026, 9, 23), date(2026, 12, 21)  # Local days, exclusive end.


@dataclass(frozen=True)
class Perimeter:
    source: str
    object_id: int
    global_id: str
    number: str | None
    name: str | None
    time: datetime
    geometry: object


def _parse(ids, geojson):
    from shapely.geometry import shape

    index = json.loads(ids)
    numbers = sorted(index['objectIds'])
    digest = sha256(json.dumps(numbers, separators=(',', ':')).encode()).hexdigest()
    if (index.get('objectIdFieldName') != 'OBJECTID' or digest != IDS
            or sha256(geojson).hexdigest() != GEOMETRY):
        raise ValueError('Historical CAL FIRE snapshot changed')
    data = json.loads(geojson)
    if (data.get('type') != 'FeatureCollection' or data.get('exceededTransferLimit')
            or data['crs']['properties']['name'] != 'EPSG:4326'
            or [f['properties']['OBJECTID'] for f in data['features']] != numbers):
        raise ValueError('Incomplete or inconsistent perimeter set')
    result = []
    for feature in data['features']:
        p = feature['properties']
        moment = datetime.fromtimestamp(p['poly_DateCurrent']/1000, timezone.utc)
        if (p['source'] not in SOURCES or p['type'] != 'Heat Perimeter'
                or not START <= moment.astimezone(ZONE).date() < END):
            raise ValueError('Unexpected perimeter origin or date')
        geometry = shape(feature['geometry'])
        if geometry.geom_type not in ('Polygon','MultiPolygon') or geometry.is_empty:
            raise ValueError('Expected a nonempty perimeter')
        result.append(Perimeter(p['source'], p['OBJECTID'], str(UUID(p['GlobalID'])),
                                p['incident_number'] or None, p['incident_name'] or None,
                                moment, geometry))
    if len({r.global_id for r in result}) != len(result):
        raise ValueError('Repeated perimeter identifier')
    return tuple(result)


def load(directory):
    root = Path(directory)
    return _parse((root/'ids.json').read_bytes(), (root/'perimeters.geojson').read_bytes())


def download(directory):
    """Only a fixed historical query. Verify both responses before creating files."""
    def fetch(**options):
        url = LAYER+'/query?'+urlencode(dict(where=WHERE, **options))
        with urlopen(url, timeout=60) as response:
            if response.geturl() != url:
                raise ValueError('Unexpected perimeter redirect')
            return response.read(10_000_000)

    ids = fetch(f='json', returnIdsOnly='true')
    geometry = fetch(f='geojson', orderByFields='OBJECTID ASC', outFields=FIELDS,
                     outSR=4326, returnGeometry='true')
    rows = _parse(ids, geometry)
    root = Path(directory)
    root.mkdir(mode=0o700, exist_ok=False)
    (root/'ids.json').write_bytes(ids)
    (root/'perimeters.geojson').write_bytes(geometry)
    return len(rows)


def _point(coords):
    from shapely.geometry import Point

    if coords is None or any(x is None for x in coords):
        return None
    x,y = coords
    if (any(type(v) not in (int,float) or not isfinite(v) for v in (x,y))
            or abs(x)>180 or abs(y)>90):
        raise ValueError('Expected finite longitude and latitude')
    return Point(x,y)


def _relation(geometry, point):
    if geometry is None or point is None:
        return 'unknown'
    if geometry.contains(point):
        return 'inside'
    return 'boundary' if geometry.touches(point) else 'outside'


def match(polygons, *, name, reported, initial, mapped):
    """All same-local-day competitors. Coordinates are (longitude, latitude)."""
    if type(reported) not in (int,float) or not isfinite(reported):
        raise ValueError('Expected discovery epoch in seconds')
    day = datetime.fromtimestamp(reported, ZONE).date()
    first, second = _point(initial), _point(mapped)
    def clean(value):
        return (value or '').strip().upper().removesuffix(' FIRE').strip()
    candidates = []
    for item in polygons:
        if item.source not in SOURCES or item.time.astimezone(ZONE).date() != day:
            continue
        # Invalid nested shells cannot be repaired without interpreting the
        # original mapping. Preserve those records, with no spatial claim.
        valid = item.geometry.is_valid
        area = item.geometry if valid else None
        candidates.append(dict(source=item.source, object_id=item.object_id,
            global_id=item.global_id, number=item.number, name=item.name,
            same_name=bool(clean(name)) and clean(name)==clean(item.name),
            time_utc=item.time.isoformat(), delta_seconds=round(item.time.timestamp()-reported,3),
            geometry_valid=valid, initial=_relation(area,first), mapped=_relation(area,second)))
    candidates.sort(key=lambda c:(c['time_utc'],c['object_id']))
    return dict(day=day.isoformat(), in_period=START<=day<END, candidates=candidates)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    print(download(parser.parse_args().directory))
