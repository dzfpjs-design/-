"""Exact UTC joins for the private DWD wind, visibility and camera replay. No live sends."""
from datetime import datetime,timedelta
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from hashlib import sha256
from scripts.fire_prior_cues import require

PAIRS = 'f75b7ff6337050317cfdf94918a64463fce9413e37b20ce4677242e04cdc567a'
WIND = {'02290':'816f5929da92ccd2e7a79d8b0bcce69ad78b26f8bee119dd898221aa01072094',
        '04501':'c412d65ed3dc25bcfc4f94703e30ec6bdf4e40cb015d72973225c8f776f72338',
        '05371':'49b36bdb23658f03b8486ac86b19c6cd49c2ba63ba429a6e3b7f4fda0159a88f'}
CAMERAS = {'Hohenpeissenberg-S':'02290','Schmuecke-SW':'04501','Wasserkuppe-SW':'05371'}


def checked(file, pin):
    raw = file.read_bytes()
    require(sha256(raw).hexdigest()==pin)
    return raw


def winds(folder, site):
    raw = checked(folder/'wind'/f'10minutenwerte_wind_{site}_akt.zip',WIND[site])
    with ZipFile(BytesIO(raw)) as archive:
        name, = [k for k in archive.namelist() if k.startswith('produkt_zehn_min_ff_')]
        lines = archive.read(name).decode('latin1').splitlines()
    header = [key.strip() for key in lines[0].split(';')]
    require(header[:4]==['STATIONS_ID','MESS_DATUM','QN','FF_10'])
    results = {}
    for line in lines[1:]:
        station,stamp,quality,value = [v.strip() for v in line.split(';')[:4]]
        require(station.zfill(5)==site and stamp not in results)
        results[stamp] = (float(value),quality)
    return results


def weather(row,lookup):
    site = row['met_station']['station']
    require(site == CAMERAS[row['camera']] and row['smoke_label'] is None and row['field_evidence'] is False)
    moment = datetime.fromisoformat(row['utc'])
    require(moment.utcoffset()==timedelta(0) and not moment.second and not moment.microsecond and moment.minute%10==0)
    wind = lookup[site].get(moment.strftime('%Y%m%d%H%M'))
    humidity = float(row['dwd']['TU']['RF_10'])
    if not wind or not (0<=wind[0]<=150 and 0<=humidity<=100):
        return None
    attrs = dict(wind_m_s=wind[0],humidity_pct=humidity)
    report = row['dwd'].get('VV')
    if report:
        require(moment.minute==0)
        value = int(report['V_VV'])
        if 0<=value<=200000:
            attrs['visibility_m'] = value
    return attrs


def originals(folder):
    shots = json.loads(checked(folder/'DWD/paired.json',PAIRS))
    require(len(shots)==len({s['sha256'] for s in shots})==len({(s['camera'],s['utc']) for s in shots})==470)
    return shots


def picture_bytes(folder, row):
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    base = (folder/'DWD').resolve()
    name = (base/row['source']).resolve()
    require(name.is_relative_to(base))
    with Image.open(BytesIO(checked(name,row['sha256']))) as image:
        require(image.size==(1920,1080))
        return picture(SimpleNamespace(rotation=0,width=image.width,height=image.height,
                                       to_image=lambda: image.convert('RGB')))


def replay(folder,provider):
    from scripts.fire_feature_maps import seal
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    from generic_agents.fire_watch_focus import location,review_cue
    from scripts.fire_bench import PRIMARY,SECONDARY,checksum
    shots = originals(folder)
    model = load_detector(provider)
    require((model.primary.digest,model.secondary.digest)==(PRIMARY,SECONDARY))
    output = []
    for item in shots:
        jpeg = picture_bytes(folder,item)
        model._history.clear()  # Ten-minute intervals, never supply corroborating frames.
        dt = datetime.fromisoformat(item['utc'])
        res = model.analyze(jpeg,captured_at=dt,scope_id='archive',source_id=item['camera'],view_id='fixed',threshold=.5)
        inspect_frames([res],[(dt,jpeg)])
        cue = location(res,.5)
        if not cue and res['visibility']=='detail' and res['category']=='weak':
            cue = review_cue(dict(res,threshold=.5))
        obs = item['dwd']
        output.append(dict(camera=item['camera'],utc=item['utc'],station=item['met_station']['station'],
            digest=item['sha256'],watch=checksum(jpeg),meters=(obs.get('VV') or {}).get('V_VV'),
            weather=(obs.get('WW') or {}).get('WW'),relative_humidity=obs['TU']['RF_10'],cue=cue,field_evidence=False,
            **{k:res.get(k) for k in ('alarm','visibility','box','category','signal_missing','smoke_probability',
                                      'secondary_score','observation_issue','follow_up','reason')}))
    return seal(folder/f'dwd-{provider}.json',dict(source=PAIRS,models=[PRIMARY,SECONDARY],rows=output))


def joins(folder):
    lookup = {site:winds(folder,site) for site in WIND}
    return [dict(camera=row['camera'],utc=row['utc'],digest=row['sha256'],weather=weather(row,lookup),
                 field_evidence=False) for row in originals(folder)]


if __name__=='__main__':
    import argparse
    from scripts.fire_feature_maps import seal
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('folder',type=Path)
    ap.add_argument('--provider',choices=('cpu','coreml'))
    args = ap.parse_args()
    print(seal(args.folder/'joined.json',dict(sources=WIND,imagery=PAIRS,rows=joins(args.folder))))
    if args.provider:
        print(replay(args.folder,args.provider))
