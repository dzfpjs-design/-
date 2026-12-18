"""Pinned PyroNear Sensitive Detector. Restricted to local retrospective imagery, no device calls."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import io
import json
import os
from pathlib import Path
import tarfile
from time import perf_counter

import cv2
import numpy as np
from generic_agents import smoke_detector as runtime
from scripts import fire_feature_maps as maps, fire_shift_lens as shift

SOURCE = 'https://huggingface.co/pyronear/yolo11s_sensitive-detector/resolve/3df695158beed0a34e2f5a48245773fd9855ddd6/onnx_cpu.tar.gz'
ARCHIVE = '4c9f243705a301abf76ef62803e158c8c47bf932f0c7f942816bef72660a6b40'
MODEL = 'cb6402cdea164ef7a4082fc726972d1cc7380239ca13d5e8adec70010991e888'
HOME = '高敏烟雾'
PARTS = (*maps.SOURCES,*shift.PARTS)
THRESHOLD = .5
STEP = 32


def weights(path):
    if path.stat().st_size!=32605576:
        raise ValueError('Invalid archive length')
    with tarfile.open(fileobj=io.BytesIO(maps.checked(path,ARCHIVE)),mode='r:gz') as tar:
        member = tar.getmember('./best.onnx')
        if not member.isfile() or member.size!=38215733:
            raise ValueError('Wrong model export')
        raw = tar.extractfile(member).read()
        if maps.digest(raw)!=MODEL:
            raise ValueError('Model changed')
        return raw


class Sensitive:
    size = 1024
    __call__ = runtime._Detector.__call__

    def __init__(self, path):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self.model = ort.InferenceSession(weights(path),sess_options=options,providers=['CPUExecutionProvider'])
        x, = self.model.get_inputs()
        y, = self.model.get_outputs()
        tags = self.model.get_modelmeta().custom_metadata_map
        if (x.name!='images' or x.type!='tensor(float)' or x.shape[1]!=3 or y.shape[1]!=5
                or tags.get('names')!="{0: 'item'}" or tags.get('imgsz')!='[1024, 1024]'
                or tags.get('task')!='detect'):
            raise ValueError('Unexpected model signature')
        self.name = x.name


def init(path):
    global detector
    cv2.setNumThreads(1)
    detector = Sensitive(path)


def image(folder,row):
    p = (folder/row['file']).resolve()
    if not p.is_relative_to(folder):
        raise ValueError('Unexpected image path')
    raw = maps.checked(p,row['digest'])
    img = runtime._decode(raw)
    if list(img.shape[1::-1])!=row['size']:
        raise ValueError('Unexpected dimensions')
    return img


def check(frames, rows):
    for src, row in zip(frames,rows,strict=True):
        score, box = row['score'], row['box']
        if (row['key']!=src['digest'] or not 0<=score<=1 or
                (box is not None and not (len(box)==4 and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1))):
            raise ValueError('Changed frame or invalid detection')


def load(path, signature, frames):
    meta = json.loads(path.read_bytes())
    if meta['plan']!=signature or maps.digest(encode(meta['rows']))!=meta['check']:
        raise ValueError('Inconsistent replay')
    check(frames,meta['rows'])
    return meta['rows']


def encode(value):
    return json.dumps(value,sort_keys=True,allow_nan=False,separators=(',',':')).encode()


def save(path, signature, rows):
    return maps.seal(path,dict(plan=signature,rows=rows,check=maps.digest(encode(rows))))


def batch(job):
    src,frames,marker,pin = job
    if marker.exists():
        return load(marker,pin,frames)
    out = []
    for f in frames:
        img = image(src,f)
        start = perf_counter()
        score,box = detector(img)
        out.append(dict(key=f['digest'],score=score,box=box,ms=round(1000*(perf_counter()-start),2)))
    check(frames,out)
    save(marker,pin,out)
    return out


def inputs(root,part):
    if part in maps.SOURCES:
        src,frames = root/maps.FILES[part][0],maps.manifest(root,part)
    elif part in shift.PARTS:
        src,frames = shift.dataset(root,part)
    else:
        raise ValueError('Unexpected source')
    if not src.resolve().is_relative_to(root):
        raise ValueError('Unexpected location')
    return src.resolve(),frames


def plan(part,frames):
    import onnxruntime as ort
    return dict(part=part,archive=ARCHIVE,model=MODEL,threshold=THRESHOLD,source=SOURCE,
                images=maps.digest(encode(frames)),size=Sensitive.size,
                code=[maps.digest(Path(f).read_bytes()) for f in (__file__,runtime.__file__)],
                versions=[cv2.__version__,np.__version__,ort.__version__])


def run(root,parts,workers):
    home = root/HOME
    model = home/'sensitive-cpu.tar.gz'
    weights(model)
    with ProcessPoolExecutor(workers,initializer=init,initargs=(model,)) as pool:
        for part in parts:
            src,frames = inputs(root,part)
            dest = home/part
            pin = maps.seal(dest/'plan.json',plan(part,frames))
            jobs = [(src,frames[i:i+STEP],dest/f'{i}.json',pin) for i in range(0,len(frames),STEP)]
            rows = []
            for i,chunk in enumerate(pool.map(batch,jobs),1):
                rows.extend(chunk)
                if i%12==0:
                    print(part,len(rows),len(frames),flush=True)
            check(frames,rows)
            print(part,len(rows),save(home/(part+'.json'),pin,rows),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('parts',nargs='+',choices=PARTS)
    parser.add_argument('--workers',type=int,default=7,choices=range(1,11))
    args = parser.parse_args()
    run(args.root.resolve(),args.parts,args.workers)
