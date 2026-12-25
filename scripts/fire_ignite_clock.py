"""Reproduce one private IGNITE UAV timing window without labeling smoke or inferring ignition.

Wang et al., IGNITE, CC BY 4.0. https://huggingface.co/datasets/Kyoma001/IGNITE-fire-dataset
Only the named public development corpus, never live measurements or sealed reviews.
"""
import argparse
from collections import defaultdict
import csv
from datetime import datetime,timedelta
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from scripts.fire_blind_infer import check,freeze
from scripts.fire_blind_server import private_folder,publish

REVISION = 'bc2608919fd3ae120f28d7d2b9786154d45a7e61'
ORIGIN = 'https://huggingface.co/datasets/Kyoma001/IGNITE-fire-dataset'
URL = ORIGIN+'/resolve/'+REVISION+'/'
PINS = {
    'README.md': '968e7e2d7726599dc9d80a402280242b4c26264011e234c285147bc9eec690a8',
    'catalog.csv': 'd88d346ed96f6f90cc9650d2268b17780ff7f26e37f8e59db17828700d807bac',
    'checksums.sha256': 'f8df98d50c29410693f1bb9601d831d6f6b673e3103ae64e280692d093aedd09',
    'metadata.jsonl': 'c7521f77f0ad28bc03ca6207eadaf53f646cb754112e9cb3181d7798a8e9fdc9',
}
SHAPE = (640,512)
# The release specifies 0.04 kelvin per raw count. 80 C lies strictly between 8828 and 8829.
MIN_DN = 8829
CLOCK = '%Y-%m-%d %H:%M:%S'
COUNTS = {'0001':439,'0002':451,'0003':460,'0004':504}


class Files:
    def __init__(self,folder,fetch):
        check(folder.absolute()==folder.resolve(),'Redirected output')
        folder.mkdir(mode=0o700,exist_ok=True)
        private_folder(folder)
        check(not any((parent/mark).exists() for parent in (folder,*folder.parents)
                      for mark in ('review.sqlite','mapping','inventory.json','public.key','private.key')),
              'Do not share output with review collections')
        self.folder,self.fetch,self.total = folder,fetch,0

    def read(self,path,pin,local=None,limit=1_100_000):
        dest = self.folder/(local or path)
        check(re.fullmatch(r'[A-Za-z0-9._/-]+',path) and '..' not in path and not path.startswith('/')
              and dest.parent==self.folder and not dest.is_symlink() and re.fullmatch('[a-f0-9]{64}',pin))
        if dest.exists():
            check(dest.is_file() and 0<dest.stat().st_size<=limit)
            data = dest.read_bytes()
        else:
            check(self.fetch,'Missing public data. Offline by default.')
            check(self.total+limit<=160_000_000,'Maximum permitted archive size reached')
            req = Request(URL+path,headers={'Accept-Encoding':'identity'})
            with urlopen(req,timeout=65) as response:
                at = urlparse(response.geturl())
                check(response.status==200 and at.scheme=='https' and at.hostname and
                      (at.hostname=='huggingface.co' or at.hostname.endswith(('.huggingface.co','.hf.co'))))
                data = response.read(limit+1)
            time.sleep(.3)
        self.total+=len(data)
        check(self.total<=160_000_000 and 0<len(data)<=limit and sha256(data).hexdigest()==pin,
              'Source size or digest changed')
        if not dest.exists():
            publish(dest,data)
        return data


def times(rows):
    """The feed stores a timezone-naive TIFF clock and a separate RGB playback clock."""
    last = None
    jumps,rounding = [],[]
    begin = datetime.strptime(rows[0]['tiff_time_iso'],CLOCK)
    for i,r in enumerate(rows):
        t = datetime.strptime(r['tiff_time_iso'],CLOCK)
        check(t==begin+timedelta(seconds=i),'Repeated or missing thermal sample')
        label = t.strftime('%Y%m%d_%H%M%S')
        check(r['aligned_id']==f'{i+1:06d}_{label}','Sequence label detached from clock')
        n,seconds = r['video_frame_index'],r['video_time_s']
        check(type(n) is int and n>=0 and isfinite(seconds) and seconds>=0)
        if abs(n-seconds*30)>.500001:
            rounding.append(i)
        if last:
            step = n-last['video_frame_index']
            check(step>0 and seconds>last['video_time_s'],'Reversed RGB clock')
            if not 29<=step<=31:
                jumps.append(dict(i=i,frame_step=step))
        last = r
    return dict(rgb_steps_outside_29_to_31=jumps,rgb_index_offset_over_half_frame=rounding)


def inputs(files):
    index = {k:files.read(k,pin,limit=1_700_000) for k,pin in PINS.items()}
    check(b'license: cc-by-4.0' in index['README.md'])
    checks = {line[66:]:line[:64] for line in index['checksums.sha256'].decode().splitlines()}
    check(len(checks)==11458 and all(checks[k]==PINS[k] for k in ('catalog.csv','metadata.jsonl')))
    runs = defaultdict(list)
    for line in index['metadata.jsonl'].splitlines():
        sample = json.loads(line)
        runs[sample['sequence_id']].append(sample)
    check({k:len(v) for k,v in runs.items()}==COUNTS)
    catalog = {r['dataset_id']:r for r in csv.DictReader(index['catalog.csv'].decode().splitlines())}
    summary = {}
    for k,rows in runs.items():
        info = catalog[k]
        check(int(info['aligned_count'])==len(rows) and
              rows[0]['aligned_id'][7:]==info['tiff_start'] and rows[-1]['aligned_id'][7:]==info['tiff_end'])
        for r in rows:
            stem = f"{k}/processed/aligned/{r['aligned_id']}/"
            for key,name in [('rgb','video.png'),('thermal_tiff','thermal.tiff'),('mask_80c','mask_80c.png')]:
                check(r[key+'_file_name']==stem+name and stem+name in checks)
            check(r['thermal_source_path']==f"{k}/raw/thermal/{r['aligned_id'][7:]}.tiff"
                  and r['thermal_source_path'] in checks)
            count = r['mask_positive_pixels']
            check(type(count) is int and 0<=count<=640*512 and r['mask_positive_fraction']==count/(640*512))
        check(sum(r['mask_positive_pixels'] for r in rows)==int(info['mask_positive_pixels']))
        summary[k] = dict(count=len(rows),source_sequence_id=info['source_sequence_id'],
                          first_nonempty_mask=next((i for i,v in enumerate(rows) if v['mask_positive_pixels']),None),
                          **times(rows))
    return checks,runs,summary


def anchors(files,checks,rows):
    key = '0001/metadata/config.json'
    config = json.loads(files.read(key,checks[key],'0001-config.json'))
    check(config['matching_strategy']=='dual_anchor_window_90' and config['video']['fps']==30)
    split = datetime.fromisoformat(config['split']['split_tiff_time'])
    for r in rows:
        at = datetime.strptime(r['tiff_time_iso'],CLOCK)
        model = config['final_time_models']['primary' if at<=split else 'secondary']
        start,end = (datetime.strptime(model[k],CLOCK) for k in ('tiff_start','tiff_end'))
        fraction = (at-start)/(end-start)
        video = model['video_start_s']+fraction*(model['video_end_s']-model['video_start_s'])+model['offset_s']
        check(0<=fraction<=1 and abs(video-r['video_time_s'])<1e-6,'Anchor mismatch')
    return checks[key]


def decode(raw,kind):
    import numpy as np
    from PIL import Image
    with Image.open(BytesIO(raw)) as im:
        check(im.size==SHAPE and im.getexif().get(274,1)==1)
        if kind=='rgb':
            check(im.format=='PNG' and im.mode=='RGB')
            im.load()
            return
        if kind=='mask_80c':
            check(im.format=='PNG' and im.mode=='P')
            return np.asarray(im).copy()
        check(im.format=='TIFF' and im.mode=='I;16')
        dn = np.asarray(im)
        check(dn.dtype==np.uint16 and dn.shape==SHAPE[::-1])
        return dn.copy()


def thermal_stats(dn,expected,mask=None):
    import numpy as np
    hot = dn>=MIN_DN
    if mask is not None:
        check(np.array_equal(hot,mask),'Published heat mask does not match calibrated pixel positions')
    pixels = int(hot.sum())
    check(type(expected) is int and expected==pixels,'Different count of hot pixels')
    # Bounding rectangle describes thermal pixels, never a smoke localization target.
    bounds = None
    if pixels:
        y,x = np.nonzero(hot)
        bounds = [int(x.min()),int(y.min()),int(x.max())+1,int(y.max())+1]
    return dict(pixels=pixels,heat_bounds_xyxy=bounds,maximum_c=round(int(dn.max())*.04-273.15,2))


def image(files,checks,row,k,i,kind):
    remote = row[kind+'_file_name']
    name = f'{k}-{i:03d}-'+remote.rsplit('/',1)[1]
    raw = files.read(remote,checks[remote],name)
    return name,checks[remote],decode(raw,kind)


def window(files,checks,runs):
    rows = runs['0001'][:100]
    check(len(rows)==100 and times(rows)==dict(rgb_steps_outside_29_to_31=[],rgb_index_offset_over_half_frame=[]))
    first = next(i for i,v in enumerate(rows) if v['mask_positive_pixels'])
    check(first==39 and len(rows)==first+61)
    result = []
    for i,row in enumerate(rows):
        rgb,rgb_hash,_ = image(files,checks,row,'0001',i,'rgb')
        thermal,thermal_hash,dn = image(files,checks,row,'0001',i,'thermal_tiff')
        mask = image(files,checks,row,'0001',i,'mask_80c')[2] if i in (38,39) else None
        stats = thermal_stats(dn,row['mask_positive_pixels'],mask)
        result.append(dict(i=i,rgb=rgb,thermal=thermal,rgb_sha256=rgb_hash,thermal_sha256=thermal_hash,
                           video_frame_index=row['video_frame_index'],video_time_s=row['video_time_s'],
                           tiff_time_iso=row['tiff_time_iso'],visual_score=row['visual_score'],
                           seconds_from_first_heat=i-first,
                           rgb_frames_from_first_heat=row['video_frame_index']-rows[first]['video_frame_index'],
                           **stats))
    return result


def run(folder,fetch=False):
    files = Files(folder,fetch)
    checks,runs,summary = inputs(files)
    config = anchors(files,checks,runs['0001'])
    rows = window(files,checks,runs)
    report = dict(origin=ORIGIN,revision=REVISION,license='CC BY 4.0',pins=PINS,config_sha256=config,
                  attribution='Wang et al. IGNITE (2026)',collection='prescribed_fire',sequence_id='0001',
                  summary=summary,timezone=None,thermal_hz=1,source_video_fps=30,minimum_dn=MIN_DN,
                  visible_smoke_onset=None,independent_wildfires=None,acceptance=False,
                  field_evidence=False,training=False,rows=rows)
    return freeze(folder/'clock.json',report)


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('folder',type=Path)
    cli.add_argument('--fetch',action='store_true',help='Read only missing, digest-pinned research files')
    args = cli.parse_args()
    print(run(args.folder,args.fetch))
