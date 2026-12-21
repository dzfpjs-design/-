"""Reproducible, private QPWS perimeter archive. No imagery or detector access."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlencode

from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

SOURCE = 'https://spatial-gis.information.qld.gov.au/arcgis/rest/services/Environment/ParksFireHistory/FeatureServer/0'
FIELDS = 'objectid,label,type,burnstatus,ignitiondate,outdate,outyear,area_ha'
WHERE = 'outyear >= 2022 OR outyear IS NULL'
PAGE = 80


def fetch(url):
    raw = subprocess.run(['curl','-qfsS','--compressed','--max-filesize','64000000',
                          '--connect-timeout','12','--max-time','60','--retry','2',
                          '--proto','=https',url], check=True, capture_output=True, timeout=210).stdout
    require(0<len(raw)<=96_000_000, 'Excessive response')
    data = json.loads(raw)
    require('error' not in data and not data.get('exceededTransferLimit'), 'Incomplete QPWS response')
    return data


def request(folder, name, url, online):
    path = folder/name
    require(path.resolve()==path.absolute(), 'Unexpected source location')
    if online and not path.exists():
        publish(path,dict(url=url,response=fetch(url)))
    record = json.loads(path.read_bytes())
    require(record['url']==url, 'Source request changed')
    return record['response']


def check_layer(layer):
    require(layer['geometryType']=='esriGeometryPolygon'
            and layer.get('datesInUnknownTimezone') is False
            and layer['dateFieldsTimeReference']['timeZoneIANA']=='Etc/UTC'
            and layer['maxRecordCount']>=PAGE and layer['objectIdField']=='objectid'
            and set(FIELDS.split(',')) <= {f['name'] for f in layer['fields']},
            'Check perimeter schema and time zone')


def check_page(data, ids):
    require(data.get('type')=='FeatureCollection' and not data.get('exceededTransferLimit')
            and len(data['features'])==len(ids), 'Incomplete geometry page')
    received = []
    for f in data['features']:
        p = f['properties']
        require(f['type']=='Feature' and set(p)==set(FIELDS.split(','))
                and p['objectid']==f['id'] and type(f['id']) is int
                and (p['outyear'] is None or p['outyear']>=2022), 'Changed fire attributes')
        received.append(p['objectid'])
    require(sorted(received)==ids, 'Perimeter IDs changed')


def inventory(folder,online=False):
    directory(folder)
    layer = request(folder,'layer.json',SOURCE+'?f=json',online)
    check_layer(layer)
    query = SOURCE+'/query?'
    url = query+urlencode(dict(where=WHERE,returnIdsOnly='true',f='json'))
    listing = request(folder,'rows.json',url,online)
    ids = sorted(listing['objectIds'])
    require(len(ids)>0 and len(set(ids))==len(ids) and all(type(i) is int and i>0 for i in ids),
            'Missing or repeated row IDs')

    def page(i):
        chunk = ids[i:i+PAGE]
        params = dict(objectIds=','.join(map(str,chunk)),outFields=FIELDS,
                      returnGeometry='true',outSR=4326,f='geojson')
        name = 'page-%05d.json'%i
        data = request(folder,name,query+urlencode(params),online)
        check_page(data,chunk)
        return name

    with ThreadPoolExecutor(2) as pool:
        names = ['layer.json','rows.json',*pool.map(page,range(0,len(ids),PAGE))]
    if online:
        last = fetch(url)
        require(sorted(last['objectIds'])==ids, 'Service changed while downloading')
    pins = {k:digest((folder/k).read_bytes()) for k in names}
    publish(folder/'catalog.json',dict(index=pins,count=len(ids),source=SOURCE,where=WHERE,
                                      training=False,field_evidence=False,acceptance=False))
    print('registry',len(ids),digest((folder/'catalog.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    require(sys.argv[2:] in ([],['--download']), 'Unexpected arguments')
    inventory(Path(sys.argv[1]),online=bool(sys.argv[2:]))
