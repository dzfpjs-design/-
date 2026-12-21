"""One new Project X development video, selected before any detector results.

Use only the original developer-year label range and the archive catalogue.
Keep the camera's local clock, pose, crop, and eight possible annotation offsets.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile

from scripts import fire_projectx_clock as clock, fire_projectx_source as source
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

MIRROR = 'https://ia902804.us.archive.org/31/items/smokenet-projectx/smokenet-projectx.zip'
OPENED = '877b2377b4cb6d1c754faebf3da477afc57bb905c3e830f233a467cee7e5940a'
NEW = '63554e3b4659522fede67b10e9962763ed4f165a5a1170b6540cb0c781ba8c95'
ANNOTATION = '6b713557e98e3292838032acdc4af7fed0389b34ad5bf3d7db080156d524b039'
SPAN = (8471060842, 8615999, '06280a101c72de53d4c267c75bdba4605ff7cbbbc9055da587152672f3380e6e')
RAW = 'e4e698af91715f07527ebdf80c5925ffe621faa1ca226c63c6ae053786d3be74'
CALIBRATION = dict(file='20160604_A view of the Pyramid Incident fire from McClellan Peak.mp4',
                   video=[5207611167], raw='b9929658d4212588a12a560dd62b741f853a649b044a29f8dfe6a79be20ca6ff')
OFFLINE = dict(training=False, field_evidence=False, acceptance=False)
RULES = dict(years=[2013, 2014, 2015, 2016], before_cs=6000, after_cs=12000,
             max_gap_cs=600, reset_cs=200, mask_bottom=26, quality=95, shifts='native-minus-offset')


def shortlist(records, opened):
    """Source size and CRC are only an exclusion test, never proof of independence."""
    check(len({v['id'] for v in records}) == len(records) and
          all(int(v['day'][:4]) in RULES['years'] for v in records), 'Wrong years or duplicates')
    used = [v for v in records if v['id'] in opened]
    check(len(used)==len(opened), 'Development list changed')
    dates = {v['day'] for v in used}
    copies = {(v['crc'], v['size']) for v in used}
    remaining = [v for v in records if v['id'] not in opened]
    unique = [v for v in remaining if v['day'] not in dates and (v['crc'],v['size']) not in copies]
    choices = [v for v in unique if v['first'] and v['shape']==(1280,720)
               and v['compressed']<=20*1024**2 and v['size']<=32*1024**2
               and 'time lapse' not in v['file'].lower()]
    return choices, [len(records),len(used),len(remaining),len(unique),len(choices)]


def inputs(folder):
    pieces = source.inputs(folder)
    previous = clock.read(folder/'opened.json',OPENED)
    opened = {v['id'] for v in previous['records']}
    original = folder/'originals'
    index = clock.read(original/'index.json',clock.INDEX)
    subset = clock.read(original/'plan.json',index['plan'])['subset']
    ten = {k for k,_ in subset}
    check(len(ten)==10 and ten <= opened and len(opened)==149 and
          digest(CALIBRATION['file']) in ten, 'Unexpected earlier comparison')
    rows = []
    with ZipFile(source.Window(sorted(pieces))) as z:
        for name in z.namelist():
            base = Path(name).name
            if not base.endswith('.mp4.xml') or base[:4] not in ('2013','2014','2015','2016'):
                continue
            key = Path(base).stem
            info = z.getinfo('smokenet-projectx/raw_data/'+key)
            check(name=='smokenet-projectx/cvat_labels/'+base and
                  z.getinfo(name).file_size<=8*1024**2, 'Changed annotation member')
            count, shape, cells = clock.frames.label(z.read(name))
            rows.append(dict(id=digest(key), file=key, day=key[:8], first=min(cells, default=None),
                             count=count, shape=shape, compressed=info.compress_size,
                             size=info.file_size, crc=info.CRC))
        choices, counts = shortlist(rows, opened)
        check(counts==[188,149,39,16,1] and choices[0]['id']==NEW, 'Unexpected selection')
        item = choices[0]
        name = item['file']
        labels = z.read('smokenet-projectx/cvat_labels/'+name+'.xml')
        check(sha256(labels).hexdigest()==ANNOTATION and item['first']==1244 and item['count']==1497,
              'Changed annotation clock')
        video = z.getinfo('smokenet-projectx/raw_data/'+name)
        offset = video.header_offset
        end = min([m.header_offset for m in z.infolist() if m.header_offset>offset]+[z.start_dir])
        check((offset,end-offset)==SPAN[:2] and video.compress_type in (0,8)
              and not video.flag_bits & 1 and 30<=end-offset-video.compress_size<=1024,
              'Changed video boundary')
    return pieces, item, clock.frames.label(labels)[2], counts


def load_video(out, pieces, item, network=False):
    offset, size, pin = SPAN
    name = str(offset)+'.bin'
    check(network or (out/name).is_file(), 'Cache missing: use fetch for this member')
    original = source.URL
    try:
        if network:
            source.URL = MIRROR
        part = source.chunk(out,offset,offset+size,name,pin)
    finally:
        source.URL = original
    with ZipFile(source.Window(sorted(pieces+[part]))) as z:
        raw = z.read('smokenet-projectx/raw_data/'+item['file'])
    check(sha256(raw).hexdigest()==RAW, 'Changed original')
    return raw


def interval(readings, first, delta):
    check(0<=delta<=7 and 0<first<len(readings)-delta and all(readings), 'Missing device clock')
    t = [clock.ticks(r[0]) for r in readings]
    lo, hi = t[first]-RULES['before_cs'], t[first+delta]+RULES['after_cs']
    indices = [i for i,x in enumerate(t) if lo<=x<=hi]
    check(indices==list(range(indices[0],indices[-1]+1)) and indices[0]<first
          and indices[-1]>first+delta, 'Incomplete observation window')
    poses = {readings[i][1] for i in indices}
    check(len(poses)==1, 'Camera pose changed')
    check(all(0<t[j]-t[i]<=RULES['max_gap_cs'] for i,j in zip(indices,indices[1:])),
          'Time reversal, duplicate or irregular break')
    omitted = dict(outside=len(t)-len(indices), other_pose=sum(r[1] not in poses for r in readings),
                   nonadvancing=sum(b<=a for a,b in zip(t,t[1:])))
    return indices, omitted


def frame_row(i, readings, start, delta, labels):
    stamp, pose = readings[i]
    at = clock.ticks(stamp)
    gap = None if i==start else (at-clock.ticks(readings[i-1][0]))*10
    boxes = [labels.get(i-d,[]) for d in range(delta+1)]
    check(all(b['box'][3]<=1054/1080 for group in boxes for b in group), 'Label under mask')
    return dict(i=i, t_ms=10*(at-clock.ticks(readings[start][0])), stamp=stamp, pose=pose,
                gap_ms=gap, reset=gap is None or gap>RULES['reset_cs']*10, labels=boxes)


def decode(folder, raw, item, marks):
    import av, numpy, PIL

    reference = clock.cached_video(folder,CALIBRATION)
    grid = clock.Grid(next(clock.stream(reference))[2])
    readings, ticks = [], []
    for i, frame, strip in clock.stream(raw):
        readings.append(grid.read(strip))
        ticks.append(frame.pts)
    first, delta = item['first'], len(readings)-item['count']
    indices, omitted = interval(readings,first,delta)
    check(len(readings)==1504 and delta==7 and indices==list(range(1219,1302)),
          'Different device timing')
    check(indices[0]>=delta and indices[-1]<item['count'], 'Labels out of range')
    frames = [frame_row(i,readings,indices[0],delta,marks) for i in indices]
    plan = dict(archive=source.RANGES, span=SPAN, video=RAW, xml=ANNOTATION, calibration=CALIBRATION,
                previously_opened=OPENED, prior_originals=clock.INDEX, source=NEW, first=first,
                omitted=omitted, delta=delta, device_clock=digest([readings,ticks]),
                exposures=frames, rules=RULES, selection=[188,149,39,16,1],
                versions=[av.__version__,numpy.__version__,PIL.__version__],
                code={p.name:source.file_hash(p) for p in map(Path,(
                    __file__,clock.__file__,clock.frames.__file__,source.__file__))}, **OFFLINE)
    return plan, grid


def export(out, raw, plan, grid, pin, verify):
    by_id = {v['i']:v for v in plan['exposures']}
    rows = []
    for i, frame, strip in clock.stream(raw):
        if i not in by_id:
            continue
        row = by_id[i]
        check(grid.read(strip)==[row['stamp'],row['pose']], 'View changed')
        path = out/f'new00-{i}.jpg'
        image = frame.to_image()
        image.paste((0,0,0),(0,1054,1920,1080))
        data = BytesIO()
        image.save(data,format='JPEG',quality=RULES['quality'],subsampling=0)
        content = data.getvalue()
        if verify:
            check(not path.is_symlink() and path.read_bytes()==content, 'Different replay image')
        else:
            clock.save(path,content)
        rows.append(dict(**row,file=path.name,sha256=sha256(content).hexdigest()))
    check(len(rows)==len(by_id), 'Partial decode')
    clip = dict(source='new00',kind='onset',delta=plan['delta'],pose=rows[0]['pose'],frames=rows)
    return dict(plan=pin,clips={'new00-onset':clip},**OFFLINE)


def main(root,out,mode,*pins):
    folder = root/'固定分区内的高清定位-0109/SmokeNet'
    check(out.resolve()==out.absolute() and not out.is_relative_to(folder), 'Unsafe destination')
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_folder(out)
    pieces, item, labels, counts = inputs(folder)
    raw = load_video(out,pieces,item,network=mode=='fetch' and not pins)
    if mode=='fetch' and not pins:
        print('selection',counts,'video',RAW)
        return
    plan, grid = decode(folder,raw,item,labels)
    pin = digest(plan)
    if mode=='plan' and not pins:
        print('plan',freeze(out/'plan.json',plan))
        return
    check(pins and pin==pins[0] and digest(clock.read(out/'plan.json',pin))==pin, 'Plan changed')
    if mode=='export' and len(pins)==1:
        print('index',freeze(out/'index.json',export(out,raw,plan,grid,pin,False)))
    elif mode=='verify' and len(pins)==2:
        index = clock.read(out/'index.json',pins[1])
        check(index==export(out,raw,plan,grid,pin,True), 'Changed sealed exposures')
        print('verified',len(plan['exposures']),plan['omitted'])
    else:
        raise ValueError('Expected fetch, plan, export PLAN or verify PLAN INDEX')


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])
