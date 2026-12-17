"""Extract public map orientation for an archival view. Never contact any camera."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from scripts.fire_incident_links import MAP, read, resolve
from scripts.fire_pair_data import freeze


def extract(text, views):
    base = text.split('sites =',1)
    if len(base)!=2:
        raise ValueError('Unexpected public camera map')
    sites, _ = json.JSONDecoder().raw_decode(base[1].lstrip())
    requested = {r['view'] for r in views}
    mapping = {}
    for site in sites.values():
        for label, camera in site.get('cams',{}).items():
            if label not in requested:
                continue
            if label in mapping:
                raise ValueError('Ambiguous map record')
            mapping[label] = dict(latitude=site['lat'], longitude=site['long'],
                azimuth_deg=camera.get('azimuth'), horizontal_view_deg=camera.get('horizontalView'),
                match='published_view')
    for label in requested-mapping.keys():
        mapping[label] = dict(match='unknown')
    return dict(source=MAP, by_view=mapping)


def run(archive, dest, download):
    views = read(archive/'views.json')
    if download:
        obj = subprocess.run(['curl','--fail','--max-time','25','--silent','--show-error',
            '--max-filesize','1600000',MAP], capture_output=True,check=True)
        freeze(dest, extract(obj.stdout.decode(),views))
    data = read(dest)
    if data['source']!=MAP:
        raise ValueError('Wrong site listing')
    results = resolve(views,read(archive/'wfigs.json'),data['by_view'])
    print('views',len(views),'matches',sum(bool(r['linked']) for r in results))
    if (archive/'crosscheck.json').is_file():
        recorded = read(archive/'crosscheck.json')['views']
        if [(r['group'],r['status'],r['linked']) for r in results] != [
                (r['group'],r['status'],r['linked']) for r in recorded]:
            raise ValueError('Public camera mapping changed')


if __name__=='__main__':
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive',type=Path)
    p.add_argument('dest',type=Path)
    p.add_argument('--download',action='store_true')
    run(**vars(p.parse_args()))
