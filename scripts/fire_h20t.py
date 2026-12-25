"""Paired-image research only. Do not send these images to an active flight or a model release."""
import argparse
import csv
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from math import dist
import os
from pathlib import Path
from statistics import median
from urllib.parse import quote
from urllib.request import urlopen
from zipfile import ZipFile

from generic_agents.fire_pair_registration import Exposure, Profile
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

ARCHIVE = "https://api.kaggle.com/v1/datasets/download/linhanqiao/visible-infrared-wildfire-experiment/"
PINS = "0cdfe66afa272d9e593e16b12723d2897548bef2adcc96711c7c439ed102a315"
SIZES = {17.1:424, 22.7:296, 31.6:647, 41.2:602, 51.2:733}
# Reported geometry, no coefficients fitted to the points below.
# https://github.com/ConcordiaNAVlab/early_wildfire_perception/blob/348aed7557f8ac14d504497a0828e50509df1392/align_ir_rgb/scripts/estimated_param.txt
CAL = Profile(visible_size=(960,770), thermal_size=(960,770), max_skew_ms=20,
              affine=(.80892,.00365467,109.598,-.00703363,.800454,45.114),
              parallax=(73.0345,-19.277), near_m=17.1,far_m=51.2)
# Separate visual AI readings of the visible plume base and the bright IR spot.
# [distance, frame, x, y, subjective uncertainty (px)]. Neither is human truth.
VIS = [[17.1,0,761,339,10],
       [17.1,181,833,354,11],
       [17.1,423,864,333,10],
       [22.7,0,880,351,8],
       [22.7,126,49,399,8],
       [22.7,295,825,356,8],
       [31.6,0,870,367,7],
       [31.6,277,450,382,7],
       [31.6,646,901,426,8],
       [41.2,0,822,346,6],
       [41.2,258,168,407,6],
       [41.2,601,None,None,None],
       [51.2,0,812,362,5],
       [51.2,314,502,364,5],
       [51.2,732,844,380,5]]
IR = [[17.1,0,728,315,4],
       [17.1,181,786,325,4],
       [17.1,423,810,309,4],
       [22.7,0,825,314,4],
       [22.7,126,160,362,3],
       [22.7,295,781,323,5],
       [31.6,0,813,335,3],
       [31.6,277,478,350,3],
       [31.6,646,837,382,3],
       [41.2,0,778,316,3],
       [41.2,258,252,371,3],
       [41.2,601,917,361,3],
       [51.2,0,767,329,3],
       [51.2,314,521,334,3],
       [51.2,732,794,344,3]]


def read(root, name, fetch):
    path = root / name
    check(path.resolve()==path)
    if fetch and not path.exists():
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        url = ARCHIVE+quote(name,safe='')+'?datasetVersionNumber=1'
        with urlopen(url,timeout=45) as response:
            raw = response.read(3_100_001)
        check(0 < len(raw) <= 3_100_000)
        if raw.startswith(b'PK\x03\x04'):
            with ZipFile(BytesIO(raw)) as bundle:
                item, = bundle.infolist()
                check(Path(item.filename).name == path.name and item.file_size <= 3_000_000)
                raw = bundle.read(item)
        publish(path, raw)
    check(path.is_file() and 0 < path.stat().st_size <= 3_000_000)
    return path.read_bytes()


def compare():
    offsets = []
    for (depth, i, x, y, ux), (second, frame, u, v, uy) in zip(VIS,IR,strict=True):
        check((depth,i)==(second,frame))
        if x is None:
            continue
        proof = Exposure(profile_sha256=CAL.pin, depth_m=depth)
        a,b,c,d,e,f = CAL.map_pair(proof,((960,770),)*2,timedelta())['forward']
        s,t = (x+.5)/960,(y+.5)/770
        estimate = ((a*s+b*t+c)*960-.5, (d*s+e*t+f)*770-.5)
        offsets.append(dict(depth=depth,frame=i,raw=dist((u,v),(x,y)),mapped=dist((u,v),estimate),
                            uncertainty_px=[ux,uy]))
    return offsets


def run(out, fetch):
    from generic_agents.smoke_detector import _decode
    from scripts import fire_lens_detect as lens

    private_folder(out)
    root = out / 'public' / 'source'
    names = {}
    selected = []
    for depth, size in SIZES.items():
        folder = f'm300_grabbed_data_1_{depth}/'*2
        choose = [round(i*(size-1)/7) for i in range(8)]
        check([row[1] for row in VIS if row[0]==depth]==[choose[i] for i in (0,3,7)])
        names[folder+'time_stamp.csv'] = None
        for i in choose:
            pair = [folder+f'{channel}/{i}.png' for channel in ('rgb','ir')]
            names.update(dict.fromkeys(pair))
            selected.append((depth,i,folder,pair))
    for name in names:
        names[name] = sha256(read(root,name,fetch)).hexdigest()
    check(len(names)==85 and digest(names)==PINS,'M300 research archive differs')
    def verified(name):
        raw = read(root,name,False)
        check(sha256(raw).hexdigest()==names[name])
        return raw
    clocks = {}
    lens.init()
    scores = []
    for depth,i,folder,pair in selected:
        if depth not in clocks:
            rows = list(csv.DictReader(verified(folder+'time_stamp.csv').decode().splitlines()))
            check(len(rows)==SIZES[depth] and all(int(r['index'])==j and 0<=int(r['nsec'])<10**9
                                               for j,r in enumerate(rows)))
            ts = [int(r['sec'])*10**9+int(r['nsec']) for r in rows]
            check(all(a<b for a,b in zip(ts,ts[1:])))
            clocks[depth]=ts
        picture, infrared = [_decode(verified(name)) for name in pair]
        check(picture.shape==infrared.shape==(770,960,3) and names[pair[0]]!=names[pair[1]])
        score, box = lens.pair.primary(picture)
        aux, region = lens.pair.secondary(picture)
        scores.append(dict(depth=depth,frame=i,relative_ns=clocks[depth][i]-clocks[depth][0],
                           primary=score,box=box,secondary=aux,region=region))
    offsets = compare()
    summary = dict(frames=len(scores),timestamps=sum(map(len,clocks.values())),
                   paired=len(offsets),missing=len(VIS)-len(offsets),
                   **{k:sum(r[k]>=.5 for r in scores) for k in ('primary','secondary')},
                   **{k:median(r[k] for r in offsets) for k in ('raw','mapped')},
                   worst=max(r['mapped'] for r in offsets))
    print(summary)
    print(freeze(out/'comparison.json',dict(summary=summary,sources=names,offsets=offsets,scores=scores,
                 weights=[lens.PRIMARY,lens.SECONDARY],profile=CAL.pin,code=sha256(Path(__file__).read_bytes()).hexdigest(),
                 acceptance=False,training=False,field_evidence=False,shutter_sync=None,temperature=None)))


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output",type=Path)
    cli.add_argument("--fetch",action="store_true")
    args=cli.parse_args()
    run(args.output.resolve(),args.fetch)
