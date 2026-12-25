"""Private replay of two annotated smoke transitions from FireMan-UAV-RGBT.

Kularatne et al., CC BY 4.0, https://doi.org/10.5281/zenodo.13732947
Only the ZIP64 directory, RGB label records and two fixed JPEG windows.
No live service, event attribution, training, reviewer data or model scores.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET
from zipfile import ZipFile
import zlib

from scripts.fire_blind_server import private_folder, publish

URL = 'https://zenodo.org/records/13732947/files/Multiclass.zip?download=1'
SIZE = 33_044_640_887
START = 33_028_791_034
TAIL = SIZE-65_633
INDEX = '482c81cfd324378900eacfd6dc288b0eeacc670e1349cbfa7bf62581cf0b8b83'
LABELS = '756ff546591ddb7e152e28c148bb68b6bfc15ab54dba9f252c9d79418462c1a3'
PHOTOS = '60f283d211776f077024e21884c21a0fd004408b744fb538a70840abed333343'
REPORT = 'ccd6ccebeec981aadbee37851ed49da0415d2e8dd079c109a464f209efb9ef13'
PREFIX = 'Multiclass/Unimodal/rgb/'
CLOCK = 'frame_index_only'
LIMIT = 40_000_000


def require(test, why='Unrecognized published archive'):
    if not test:
        raise ValueError(why)


def pin(data):
    return sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False).encode()+b'\n'


def save(path,data):
    if not path.exists() and not path.is_symlink():
        publish(path,data)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size==len(data)
            and path.read_bytes()==data,'Output changed')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def request(lo,hi):
    req = Request(URL,headers={'Range':f'bytes={lo}-{hi-1}','Accept-Encoding':'identity'})
    with build_opener(NoRedirect()).open(req,timeout=60) as response:
        require(response.status==206 and response.getheader('content-range')==f'bytes {lo}-{hi-1}/{SIZE}'
                and response.getheader('content-encoding') in (None,'identity'),
                'Exact range unavailable. Stopping without reading a full response.')
        data = response.read(hi-lo)
        require(len(data)==hi-lo,'Short range')
        return data


class Cache:
    """Offline unless explicitly enabled. Reserve each request once, including failed ones."""
    def __init__(self,root,fetch):
        require(root.absolute()==root.resolve(),'Linked output')
        root.mkdir(mode=0o700,exist_ok=True)
        private_folder(root)
        for directory in [root,*root.parents]:
            require(not any((directory/name).exists() for name in
                            ('inventory.json','review.sqlite','mapping','public.key','private.key')),
                    'Keep public development images separate from blind review')
        for field in ('frames','frames/train_013','frames/val_003'):
            path = root/field
            path.mkdir(mode=0o700,exist_ok=True)
            private_folder(path)
        self.root,self.fetch,self.reserved = root,fetch,0

    def part(self,lo,hi):
        self.reserved += hi-lo
        require(0<=lo<hi<=SIZE and self.reserved<=LIMIT)
        path = self.root/f'part-{lo}-{hi}.bin'
        receipt = path.with_suffix('.json')
        if not path.exists():
            lock = self.root/f'request-{lo}-{hi}.json'
            require(self.fetch and not path.is_symlink() and not receipt.exists()
                    and not receipt.is_symlink() and not lock.exists() and not (self.root/'stop.json').exists(),
                    'Missing range or earlier request incomplete')
            info = dict(lo=lo,hi=hi,url=URL,fetch=datetime.now(timezone.utc).isoformat())
            publish(lock,encode(info))
            try:
                data = request(lo,hi)
            except (ValueError,OSError) as exc:
                publish(self.root/'stop.json',encode(dict(info,status=getattr(exc,'code',None))))
                raise
            save(path,data)
            save(receipt,encode(dict(info,received=hi-lo,status=206,sha256=pin(data),
                                     content_range=f'bytes {lo}-{hi-1}/{SIZE}')))
            time.sleep(2)
        require(not path.is_symlink() and path.is_file() and path.stat().st_size==hi-lo and
                not receipt.is_symlink() and receipt.is_file() and receipt.stat().st_size<=2048)
        info = json.loads(receipt.read_bytes())
        data = path.read_bytes()
        require((info['url'],info['lo'],info['hi'],info['received'],info['sha256'],info['status'],
                 info['content_range'])==(URL,lo,hi,hi-lo,pin(data),206,f'bytes {lo}-{hi-1}/{SIZE}'),
                'Range changed')
        return data


class Directory(io.BytesIO):
    """ZIP64 offsets refer to the whole file. Only the pinned directory is in memory."""
    def tell(self):
        return START+super().tell()

    def seek(self,position,whence=0):
        return START+super().seek(position-START if whence==0 else position,whence)


def member(info,data):
    require(data[:4]==b'PK\x03\x04' and info.compress_type in (0,8) and
            0<info.file_size<14_000_000 and 0<info.compress_size<len(data)<info.compress_size+1024)
    names,extra = struct.unpack_from('<HH',data,26)
    require(data[30:30+names].decode('ascii')==info.filename)
    start = 30+names+extra
    core = data[start:start+info.compress_size]
    require(len(core)==info.compress_size)
    if info.compress_type==8:
        codec = zlib.decompressobj(wbits=-15)
        raw = codec.decompress(core,info.file_size+1)
        require(codec.eof and not codec.unused_data)
    else:
        raw = core
    require(len(raw)==info.file_size and zlib.crc32(raw)==info.CRC)
    return raw


def batches(infos,ends):
    """Combine adjacent members only. No unrelated pictures are requested."""
    spans = []
    for start in sorted(i.header_offset for i in infos):
        if spans and start==spans[-1][1]:
            spans[-1] = spans[-1][0],ends[start]
        else:
            spans.append((start,ends[start]))
    return spans


def onset(doc):
    images = sorted(doc.findall('image'),key=lambda a:int(a.get('id')))
    for i,frame in enumerate(images):
        require(frame.get('name')==f'frame_{i:06d}' and int(frame.get('id'))==i)
    def present(f,tag):
        values = {x.text for x in f.findall(f"tag[@label='{tag}']/attribute[@name='{tag}_presence']")}
        return True if values=={'yes'} else False if values=={'no'} else None
    smoke = [present(f,'smoke') for f in images]
    fire = [present(f,'fire') for f in images]
    boxes = [f.findall("box[@label='smoke_region']") for f in images]
    first = next((i for i,x in enumerate(smoke) if x),None)
    located = next((i for i,x in enumerate(boxes) if x),None)
    burning = next((i for i,x in enumerate(fire) if x),None)
    eligible = bool(first and located is not None and first<=located<first+48 and first>=16 and first+48<=len(images)
                    and all(smoke[i] is False and fire[i] is False and not boxes[i] for i in range(first))
                    and all(smoke[i] is True for i in range(first,first+48)))
    profile = dict(first_smoke=first,first_box=located,first_fire=burning)
    return images,smoke,fire,boxes,eligible,profile


def frame_info(images,smoke,fire,boxes,profile,stream,i,raw):
    from PIL import Image
    frame = images[i]
    w,h = int(frame.get('width')),int(frame.get('height'))
    require(0 < w*h <= 3840*2160)
    with Image.open(io.BytesIO(raw)) as photo:
        require(photo.format=='JPEG' and photo.size==(w,h) and photo.getexif().get(274,1)==1)
        photo.load()
    def attribute(key):
        values = {x.text for x in frame.findall(f"tag/attribute[@name='{key}']")}
        require(len(values)==1)
        return values.pop()
    coords = []
    for box in boxes[i]:
        x,y,r,b = [float(box.get(k))/scale for k,scale in zip(('xtl','ytl','xbr','ybr'),(w,h,w,h))]
        require(0<=x<r<=1 and 0<=y<b<=1 and box.get('occluded')=='0')
        coords.append([x,y,r,b])
    return dict(stream=stream,frame=i,file=f'frames/{stream}/frame_{i:06d}.jpg',sha256=pin(raw),
                smoke=smoke[i],fire=fire[i],boxes=coords,box_sources=[t.get('source') for t in boxes[i]],
                width=w,height=h,camera=attribute('camera_perspective'),interaction=attribute('smoke_interaction'),
                intensity=attribute('smoke_intensity'),**profile)


def profiles(cache):
    tail = cache.part(TAIL,SIZE)
    data = cache.part(START,TAIL)+tail
    require(pin(data)==INDEX,'Changed ZIP directory')
    with ZipFile(Directory(data)) as archive:
        entries = archive.infolist()
    directory = {i.filename:i for i in entries}
    offsets = [i.header_offset for i in entries]+[START]
    require(len(entries)==len(directory)==103067 and offsets==sorted(set(offsets)))
    ends = dict(zip(offsets[:-1],offsets[1:]))
    rgb = {k[len(PREFIX):]:v for k,v in directory.items() if k.startswith(PREFIX)}
    xmls = sorted(k for k in rgb if k.endswith('/annotations.xml'))
    require(len(xmls)==34)
    blobs = {}
    for name in ['rgb_modality.csv']+xmls:
        start = rgb[name].header_offset
        blobs[name] = cache.part(start,ends[start])
    require(pin(b''.join(blobs.values()))==LABELS,'Changed label collection')
    csv = member(rgb['rgb_modality.csv'],blobs.pop('rgb_modality.csv')).decode('ascii').splitlines()
    photos = {k for k in rgb if k.endswith('.jpg')}
    require(len(csv)==len(set(csv))==69902 and len(photos)==69871 and photos<=set(csv)
            and (set(csv)-photos)<=set(xmls))
    clips,windows,seen = [],[],set()
    for name,blob in blobs.items():
        xml = member(rgb[name],blob)
        require(b'<!' not in xml)
        doc = ET.fromstring(xml)
        images,smoke,fire,boxes,eligible,profile = onset(doc)
        split,video,_ = name.split('/')
        stream = split+'_'+video.split('_')[1]
        task = doc.find('meta/task')
        count = len(images)
        complete = (task.findtext('size')==str(count) and task.findtext('start_frame')=='0'
                    and task.findtext('stop_frame')==str(count-1) and not task.findtext('frame_filter'))
        files = [f"{split}/{video}/images/{frame.get('name')}.jpg" for frame in images]
        require(len(set(files))==count and not seen.intersection(files))
        seen.update(files)
        clips.append(dict(stream=stream,count=count,metadata_complete=complete,
                          smoke_no_box=sum(s is True and not b for s,b in zip(smoke,boxes)),
                          no_smoke_with_box=sum(s is False and bool(b) for s,b in zip(smoke,boxes)),
                          selected=complete and eligible,**profile))
        if complete and eligible:
            first = profile['first_smoke']
            positions = range(first-16,first+48)
            infos = [rgb[files[i]] for i in positions]
            windows.append((stream,positions,infos,images,smoke,fire,boxes,profile))
    require(seen==photos and [r[0] for r in windows]==['train_013','val_003'])
    require([r['stream'] for r in clips if not r['metadata_complete']]==['test_003'])
    tallies = Counter(k.split('/')[2] for k in directory if k.endswith('.jpg'))
    require(tallies=={'rgb':69871,'thermal':33052})
    return windows,ends,dict(clips=clips,counts=dict(tallies),clock=CLOCK,infrared_pairs=None,
                             csv_non_images=len(csv)-len(photos),labels_sha256=LABELS,index_sha256=INDEX)


def run(root,*,fetch=False):
    cache = Cache(root,fetch)
    windows,ends,report = profiles(cache)
    spans = [pair for w in windows for pair in batches(w[2],ends)]
    chunks = {(lo,hi):cache.part(lo,hi) for lo,hi in spans}
    require(len(chunks)==len(spans)==9 and pin(b''.join(chunks.values()))==PHOTOS,
            'Changed transition windows')
    rows = []
    for stream,positions,infos,images,smoke,fire,boxes,profile in windows:
        for i,info in zip(positions,infos):
            start = info.header_offset
            lo,hi = next(pair for pair in spans if pair[0]<=start<pair[1])
            raw = member(info,chunks[lo,hi][start-lo:ends[start]-lo])
            row = frame_info(images,smoke,fire,boxes,profile,stream,i,raw)
            save(root/row['file'],raw)
            rows.append(row)
    require(len(rows)==len({row['sha256'] for row in rows})==128 and cache.reserved==38286980)
    meta = dict(source='10.5281/zenodo.13732947',version='1.0.0-beta.2',training=False,
                acceptance=False,field_evidence=False,independent_fires=None)
    index = encode(dict(archive_index=INDEX,rows=rows,clock=CLOCK,**meta))
    require(pin(index)==REPORT)
    save(root/'frames.json',index)
    summary = encode(dict(**meta,**report,frames_sha256=REPORT,bytes_read=cache.reserved,
                          photos_sha256=PHOTOS,geolocation=None,camera_motion=None,frame_rate=None))
    save(root/'transitions.json',summary)
    return pin(summary)


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('out',type=Path)
    cli.add_argument('--fetch',action='store_true',help='Read only the pinned byte ranges of the public ZIP')
    args = cli.parse_args()
    print(run(args.out,fetch=args.fetch))
