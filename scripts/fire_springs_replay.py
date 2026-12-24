"""Replay two complete, already-opened 20-minute camera windows, without joining their labels."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import multiprocessing as mp
import re
from pathlib import Path
import subprocess
import sys


def encode(directory):
    # Keep PyAV in its own process, separate from OpenCV's bundled codec library.
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    from scripts.fire_gateway_keyframes import keyframe
    def require(test, message):
        if not test:
            raise ValueError(message)
    require('cv2' not in sys.modules, 'Decode the recording in a clean PyAV process')
    for spec in json.load(sys.stdin):
        require(re.fullmatch(r'[a-f0-9]{64}\.jpg',spec['file']) and
                re.fullmatch(r'[a-f0-9]{64}',spec['sha']), 'Invalid source name')
        source=directory/'raw'/spec['file']
        require(not source.is_symlink() and 0<source.stat().st_size<=5000000,'Invalid source')
        raw=source.read_bytes()
        require(sha256(raw).hexdigest()==spec['sha'], 'Source changed')
        with Image.open(BytesIO(raw)) as image:
            require(image.size==(3072,2048), 'Unexpected camera dimensions')
            frame,_ = keyframe(image.convert('RGB'))
        photo=frame.to_image()
        target=directory/'views'/spec['sha']
        require(not target.is_symlink() and len(spec['windows'])==5,'Invalid view folder')
        target.mkdir(parents=True,exist_ok=True)
        for i,bounds in enumerate(spec['windows']):
            x,y,r,b=bounds
            require(0<=x<r<=image.width and 0<=y<b<=image.height, 'Wrong dimensions')
            tile=photo.crop(bounds)
            tile.thumbnail((1280,720))
            jpg=BytesIO()
            tile.save(jpg,format='JPEG',quality=72,optimize=False)
            blob=jpg.getvalue()
            require(i!=0 or blob==picture(frame), 'Gateway conversion drift')
            path=target/f'{i}.jpg'
            require(not path.is_symlink(),'Unexpected link')
            if path.exists():
                require(path.read_bytes()==blob, 'Changed local view')
            else:
                from tempfile import NamedTemporaryFile
                with NamedTemporaryFile(dir=target, delete=False) as tmp:
                    tmp.write(blob)
                Path(tmp.name).replace(path)


def replay(root, output, pin):
    from scripts import fire_multibox_replay as models, fire_springs_source as source
    from scripts.fire_feature_maps import checked, digest, seal
    from scripts.fire_onset import require

    folder=output/'springs'
    previous=output/'predictions'
    index=json.loads(checked(previous/'index.json',pin))
    spec=index['spec']
    require(json.loads(checked(previous/'spec.json',spec))==models.snapshot(), 'Different processor')
    source.load(root,folder)
    records=json.loads(checked(folder/'source.json',source.MANIFEST))
    size=list(models.controls.NATIVE)
    windows=models.parts.windows(size)
    payload=[dict(sha=r['sha'], file=r['key'], windows=windows) for r in records]
    subprocess.run([sys.executable,'-B','-m','scripts.fire_springs_replay','encode',str(root),
                    str(output),pin], input=json.dumps(payload).encode(),timeout=150,check=True)
    files, inputs, jobs = {}, {}, []
    for item in records:
        key=item['sha']
        paths=[folder/'views'/key/f'{i}.jpg' for i in range(5)]
        meta=dict(size=size,images=[digest(p.read_bytes()) for p in paths])
        inputs[key]=meta
        gateway=meta['images'][0]
        if item['known']:
            require(index['joins']['archive'][key]==gateway, 'Different original gateway frame')
            raw=models.controls.checkpoint(previous/'rows'/(gateway+'.json'))
            require(digest(raw)==index['files'][gateway], 'Previous output changed')
            models.validate(json.loads(raw),meta,spec)
            files[gateway]=digest(raw)
        else:
            require(gateway not in index['files'], 'Unreported overlap')
            jobs.append((folder,spec,meta,paths))
    require(len(files)==9 and len(jobs)==29, 'Window split changed')
    todo=[]
    for job in jobs:
        if (folder/'rows'/(job[2]['images'][0]+'.json')).exists():
            gateway,checksum=models.infer(job)
            files[gateway]=checksum
        else:
            todo.append(job)
    with ProcessPoolExecutor(4,mp_context=mp.get_context('spawn'),initializer=models.initialize,
                             initargs=(root,)) as executor:
        for gateway,checksum in executor.map(models.infer,todo):
            require(gateway not in files,'Duplicate gateway exposure')
            files[gateway]=checksum
    require(len(files)==len(inputs)==38, 'Incomplete camera sequence')
    return seal(folder/'index.json',dict(source=source.MANIFEST,previous=pin,spec=spec,
                files=files,inputs=inputs,procedure=digest(Path(__file__).read_bytes())))


if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('action',choices=('replay','encode'))
    cli.add_argument('root',type=Path)
    cli.add_argument('output',type=Path)
    cli.add_argument('index')
    args=cli.parse_args()
    if args.action=='encode':
        encode(args.output/'springs')
    else:
        print(replay(args.root,args.output,args.index))
