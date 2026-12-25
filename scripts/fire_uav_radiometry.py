"""Synchronized sample diagnostics for the opened IGNITE clip. No field submission."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image

from generic_agents import fire_radiometry as thermal
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder
from scripts.fire_rtdetr_private import verified

CLOCK = 'b75f868f5b69815dcc2753dd301af894a9fdfb20799d7badd952fdce35ed9295'


def load(root):
    rows = json.loads(verified(root/'clock.json', CLOCK))['rows']
    check([row['i'] for row in rows]==list(range(100)))
    return rows


def pair(root, row):
    parts = []
    for member in ('rgb','thermal'):
        path = root/row[member]
        check(path.parent==root)
        parts.append(verified(path,row[member+'_sha256']))
    with Image.open(BytesIO(parts[1]),formats=['TIFF']) as image:
        check(image.size==thermal.SIZE and image.mode=='I;16' and image.n_frames==1)
        raw = image.tobytes()
    reading = thermal.reading(raw)
    check(reading['pixels_80c']==row['pixels'] and abs(reading['peak_c']-row['maximum_c'])<.001)
    check(thermal.hot(thermal.raster(raw)).getbbox()==(tuple(row['heat_bounds_xyxy']) if row['pixels'] else None))
    return parts[0],raw,reading


def run(root,out):
    from generic_agents.smoke_detector import _decode
    from scripts import fire_lens_detect as lens
    from scripts.fire_bench import PRIMARY, SECONDARY
    private_folder(out)
    lens.init()
    rows = load(root)
    plan = freeze(out/'uav-plan.json',dict(source=CLOCK,models=[PRIMARY,SECONDARY],clock='clip_relative',
        code=[sha256(Path(s).read_bytes()).hexdigest() for s in (__file__,thermal.__file__)],
        field_evidence=False,acceptance=False,training=False))
    events=[]
    for row in rows:
        rgb,raw,reading = pair(root,row)
        image = _decode(rgb)
        check(image.shape[:2]==thermal.SIZE[::-1])
        a,box = lens.pair.primary(image)
        b,aux = lens.pair.secondary(image)
        events.append(dict(i=row['i'],rgb_sha256=row['rgb_sha256'],raster_sha256=sha256(raw).hexdigest(),
                           reading=reading,primary=a,box=box,secondary=b,auxiliary=aux,
                           frame=row['video_frame_index'],tiff_time=row['tiff_time_iso']))
    print(freeze(out/'uav.json',dict(plan=plan,events=events)))
    for key in ('pixels_80c','primary','secondary'):
        indices = [e['i'] for e in events if (e['reading'][key]>0 if key=='pixels_80c' else e[key]>=.5)]
        print(key,len(indices),indices[:10])


if __name__=='__main__':
    run(*(Path(s).resolve() for s in sys.argv[1:]))
