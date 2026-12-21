"""Post-prediction checks at fixed cells. No adjustment to the frozen test denominators."""
from collections import defaultdict
from datetime import datetime,timedelta
import os
from pathlib import Path
import sys

from scripts import fire_nsw_surface as surface, fire_nsw_surface_replay as replay
from scripts import fire_tas_cloud as cloud, fire_tas_replay as tas, fire_tas_polar as polar
from scripts.fire_nsw_archive import directory, require
from scripts.fire_occurrence_source import digest, publish, verified_json

ORIGIN = (140,-40)
OCCURRENCE = '7d70145c176fcf798b8b296f52d2baae7112b9daf71e459993269b93c2b18b70'
MASKS = '0b1ec601e91d9cd3cf9e0fda196c3ac6573d28885b57295caf69a3795742f35a'


def days_before(history,slot):
    # Use only UTC dates ending before both scans, up to one year back.
    end = (slot-timedelta(minutes=10)).date()
    return {k:sum(end-timedelta(days=365)<=t<end for t in times) for k,times in history.items()}


def table(folder):
    from urllib.request import urlopen
    from scripts.fire_satellite_match import _store
    name = surface.name(ORIGIN)
    path = folder/name
    require(not path.is_symlink(),'Linked occurrence map')
    if not path.exists():
        url = surface.BASE+name
        with urlopen(url,timeout=90) as reply:
            require(reply.status==200 and reply.url==url,'Missing source')
            raw = reply.read(65_000_000)
        require(digest(raw)==OCCURRENCE,'Updated map')
        _store(path,raw)
    require(digest(path.read_bytes())==OCCURRENCE,'Modified map')
    return path


def run(nsw,folders,masks,dest):
    import rasterio
    from rasterio.transform import from_origin
    history = defaultdict(set)
    for stamp,signal in polar.detections(nsw):
        if signal['kind']=='2':
            history[surface._pixel(signal['lat'],signal['lon'])].add(stamp.date())
    cloud_data = verified_json(masks/'masks.json',MASKS)
    group = verified_json(masks/'inventory.json',cloud_data['inventory'])
    require(group['slots']==cloud.selection(folders),'Replaced cloud footprint')
    remaining = dict(cloud_data['records'])
    footprints = directory(dest/'footprints')
    answers = {}
    with rasterio.open(table(dest),driver='GTiff') as tile:
        step = 1/surface.SCALE
        require(tile.width==tile.height==40000 and tile.count==1 and tile.crs.to_epsg()==4326
                and tile.dtypes==('uint8',) and tile.transform.almost_equals(from_origin(*ORIGIN,step,step),1e-11),
                'Grid mismatch')
        for root,proof in zip(folders,cloud.RESULTS,strict=True):
            cohort = verified_json(root/'comparison.json',proof)
            baseline = verified_json(root/'predictions.json',cohort['predictions'])
            recipe = verified_json(root/'protocol.json',baseline['protocol'])
            tas.checked(root/'scans',recipe['files'],baseline['manifest'])
            for result in cohort['rows']:
                key = result['key']
                current = baseline['rows'][key]['current']
                prior = baseline['rows'][key]['previous']
                slot = datetime.fromisoformat(result['slot'])
                x,y = current['pixel']
                cells = surface.footprint({ORIGIN:tile},(x,y),days_before(history,slot),origin=ORIGIN)
                path = footprints/f'{x}-{y}.json'
                publish(path,dict(point=[x,y], slot=result['slot'],cells=cells,policy=surface.POLICY))
                pin = digest(path.read_bytes())
                prefix = 'H08-' if result['satellite']=='Himawari-8' else ''
                require(tas.handover(slot)==tas.handover(slot-timedelta(minutes=10)), 'Handover boundary')
                _,info = replay.measure((root/'scans',prefix+key,surface._coordinates(x,y),pin,slot,current,prior,dest))
                require(info['before']==baseline['rows'][key]['decisions'] and key not in answers,
                        'Prior judgment changed or repeated point')
                # Inspect the previously frozen earlier scene only to explain timing gaps.
                previous_aligned = tas.study.aligned(result['polar'],prior)
                info.update(mask=remaining.pop(key),footprint=pin,earlier_aligned=previous_aligned,
                            current_eligible=result['eligible'],earlier_eligible=bool(
                                previous_aligned and tas.study.eligible(prior)))
                answers[key] = info
    require(not remaining,'Unused cloud observations')
    publish(dest/'verification.json',dict(cloud=MASKS,water=OCCURRENCE,records=answers,
                                          historical_only=True,field_evidence=False,acceptance=False))
    print(len(answers),digest((dest/'verification.json').read_bytes()))


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]),list(map(Path,sys.argv[2:4])),Path(sys.argv[4]),directory(sys.argv[5]))
