"""Offline counterexample to location-based dismissal. Opened Pyro-SDIS train data only."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import sys

from generic_agents.smoke_sequence import _aligned

SHARD, GROUP = 'train-00001-of-00003', 3
TAIL = '45696c13a118bfb554a7eb3c888838239d62b7df42c4ac2f93b787536677edad'
HEADER = '4344519fe74165c9eb66764175415265bb988a3ab5abf105ac47114067695e56'
IMAGES = 'fd7cc1943d7fb26becffb24cb5eb35b51a9308151cff3ed00c703ae0e9402779'
PRIOR = ('2023-10-16T08-47-33','2023-10-17T07-23-54','2023-10-18T09-55-32')
CURRENT = '2023-10-23T08-09-38'
STAMP = '%Y-%m-%dT%H-%M-%S'


def checksum(data):
    return sha256(data).hexdigest()


def block(root,lo,hi,pin):
    for name in ('同源复测','外部干扰'):
        path = root/name/'pieces'/f'{SHARD}.{lo}-{hi}.bin'
        if path.resolve()!=path:
            raise ValueError('Redirected cache')
        if path.is_file():
            if path.stat().st_size!=hi-lo or not 0<hi-lo<25_000_000:
                raise ValueError('Changed source interval')
            data = path.read_bytes()
            if checksum(data)!=pin:
                raise ValueError('Changed source hash')
            return data
    raise ValueError('Missing pinned training block')


def samples(root):
    import pyarrow.parquet as pq
    from scripts import fire_contrast_source as source
    from scripts.fire_cue_history_sdis import FILES,REVISION,locked_file,read,require
    from scripts.fire_matched import parse_boxes

    require(source.REVISION==REVISION, 'Changed publisher version')
    size = source.SHARDS[SHARD]
    sparse = source.Sparse(SHARD,block(root,size-65536,size,TAIL))
    table = pq.ParquetFile(sparse,pre_buffer=False)
    for image,pin in [(False,HEADER),(True,IMAGES)]:
        lo,hi = source.bounds(table.metadata,GROUP,image)
        sparse.fields.append((lo,block(root,lo,hi,pin)))
    headers = table.read_row_group(GROUP,columns=source.COLUMNS,use_threads=False).to_pylist()
    images = table.read_row_group(GROUP,columns=['image'],use_threads=False).column(0)
    hard = read(locked_file(root,'外部干扰/manifest.json'),FILES['外部干扰/manifest'])
    verified = {r['sha256'] for r in hard if r['label_basis']=='publisher_confirmed_no_smoke_v2_false_positive'
                and r['truth']==0 and r['revision']==REVISION}
    result = []
    for i,row in enumerate(headers):
        stamp = row['date']
        if (row['partner'],row['camera'])!=('force-06','valbonne-67') or not (
                stamp in PRIOR or stamp.startswith('2023-10-23T')):
            continue
        name = f'force-06_valbonne-67_{stamp}.jpg'
        require(row['image_name']==name and datetime.strptime(stamp,STAMP).strftime(STAMP)==stamp,
                'Unexpected source identity')
        raw = images[i].as_py()['bytes']
        labels = parse_boxes(row['annotations'])
        require(bool(labels) != (checksum(raw) in verified), 'Unverified or contradictory label')
        result.append((stamp,raw,labels,i))
    result.sort(key=lambda item:item[0])
    require(len(result)==len({r[0] for r in result})==len({checksum(r[1]) for r in result})==13
            and tuple(t for t,_,y,_ in result if not y)==PRIOR+('2023-10-23T06-52-37',)
            and CURRENT in {r[0] for r in result},'Incomplete challenge')
    return result


def classify(rows):
    """Counterfactual frame decisions. Read only past detections, never labels."""
    previous = None
    result = []
    for row in rows:
        at = datetime.strptime(row['time'],STAMP)
        if previous and at<=previous[0]:
            raise ValueError('Reordered or repeated frame')
        area = row['area']
        primary = row['primary']>=.5
        if primary and not area:
            raise ValueError('Missing primary box')
        # Two adjacent captures with primary boxes at the same location, <=10 s apart.
        pair = bool(primary and previous and (at-previous[0]).total_seconds()<=10
                    and previous[1] and _aligned(area,previous[1],.4))
        result.append(dict(primary=primary,secondary=row['secondary']>=.5,
                           adjacent_pair=pair,drop_on_history=primary and not row['matches']))
        previous = at,area if primary else None
    return result


def evaluate(rows):
    decisions = classify(rows)
    times = [datetime.strptime(row['time'],STAMP) for row in rows]
    start = next(t for t,r in zip(times,rows) if r['labels'])
    result = {}
    for policy in decisions[0]:
        positives,negative,unlocated = [],0,0
        for t,r,d in zip(times,rows,decisions,strict=True):
            if d[policy]:
                if not r['labels']:
                    negative += 1
                elif r['secondary_iou' if policy=='secondary' else 'primary_iou']>=.5:
                    positives.append(int((t-start).total_seconds()))
                else:
                    unlocated += 1
        result[policy] = dict(located=len(positives),unlocated=unlocated,negative_triggers=negative,
                              first_located_after_first_annotation_s=min(positives,default=None))
    return result


def run(root,out):
    from generic_agents import fire_history_scene as scene
    from generic_agents.smoke_detector import _decode
    from scripts import fire_lens_detect as lens
    from scripts.fire_blind_infer import freeze
    from scripts.fire_blind_server import publish,private_folder
    from scripts.fire_cue_history_sdis import REVISION,iou,require
    from scripts.fire_history_replay import box

    out.mkdir(mode=0o700,exist_ok=True)
    private_folder(out)
    source = samples(root.resolve())
    lens.init()
    history,rows = [],[]
    for stamp,raw,targets,index in source:
        image = _decode(raw)
        p,b = lens.pair.primary(image)
        q,c = lens.pair.secondary(image)
        area = box(dict(primary=p,secondary=q,primary_box=b,anchor=c))
        features = scene.descriptor(raw)
        require(features and 0<=p<=1 and 0<=q<=1,'Invalid frame or probability')
        matches = [t for t,old,bg in history if area and scene.comparable(features,bg,area,old)]
        rows.append(dict(time=stamp,key=checksum(raw),row=index,labels=targets,area=area,
                         primary=p,secondary=q,matches=matches,
                         primary_iou=max((iou(b,y) for y in targets),default=0),
                         secondary_iou=max((iou(c,y) for y in targets),default=0)))
        if stamp in PRIOR:
            require(area and not targets,'Invalid reference')
            history.append((stamp,area,features))
        if stamp==CURRENT:
            path = out/f'force-06_valbonne-67_{stamp}.jpg'
            try:
                publish(path,raw)
            except FileExistsError:
                require(not path.is_symlink() and path.read_bytes()==raw,'Changed replay photograph')
    outcome = dict(acceptance=False,selection='post_hoc_train_counterexample',clock='source_wall_unknown_zone',
                   revision=REVISION,shard=SHARD,group=GROUP,blocks=[TAIL,HEADER,IMAGES],
                   code=checksum(Path(__file__).read_bytes()),matcher=checksum(Path(scene.__file__).read_bytes()),
                   models=[lens.PRIMARY,lens.SECONDARY],prior=rows[:3],current=rows[3:],results=evaluate(rows[3:]))
    return freeze(out/'result.json',outcome)


if __name__=='__main__':
    print(run(*map(Path,sys.argv[1:])))
