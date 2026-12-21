"""Same-cell historical reference layer for retrospective satellite images."""
from scripts.fire_nsw_archive import require
from scripts.fire_nsw_mask import PLAN
from scripts.fire_nsw_surface_replay import MASKS, SOURCE, surface
from scripts.fire_occurrence_source import verified_json

REPORT='bb5e3f2bd02a5ec2fade82f416ba098d7a0e1dc1cc30b166640aa912942880a0'


def layers(folder,rows,mask_digest):
    study=verified_json(folder/'comparison.json',REPORT)
    manifest=verified_json(folder/'surface.json',SOURCE)
    require(study['masks']==mask_digest==MASKS and study['surface']==SOURCE and manifest['plan']==PLAN
            and not study['field_evidence'] and not study['acceptance'] and manifest['policy']==surface.POLICY,
            'Different background study')
    expected={row['key'] for row in rows if row.get('cloud')}
    require(len(expected)==319 and expected==study['records'].keys(),'Incomplete overlay')
    for r in rows:
        if not r.get('cloud'):
            yield r
            continue
        entry=study['records'][r['key']]
        loc=entry['current']['pixel']
        require(r['current']['pixel']==loc and r['observed_at']==entry['current']['observed_at']
                and all(r[k]==v for k,v in entry['before'].items()),'Observation mismatch')
        name='%d-%d'%tuple(loc)
        grid=verified_json(folder/'footprints'/(name+'.json'),manifest['pages'][name])
        cells=grid['cells']
        require(grid['point']==loc and len(cells)==441 and cells[220]==entry['center'],'Wrong surface grid')
        overlay=dict(water=[i for i,c in enumerate(cells) if c['water']=='majority'],
                     static=[i for i,c in enumerate(cells) if c['static']],
                     missing=[i for i,c in enumerate(cells) if c['water']=='incomplete'],
                     changed=entry['changed'],after=entry['after'])
        yield r | dict(surface=overlay)
