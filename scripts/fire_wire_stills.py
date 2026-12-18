"""Independent frames at camera resolution. Seal predictions before joining any annotations."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys

from scripts.fire_alert_video import checked,save
from scripts.fire_clock_probe import save_receipt
from scripts.fire_wire_compare import candidate,init,POLICY
from scripts.fire_bench import PRIMARY,SECONDARY
from scripts.fire_onset import read,require
from scripts import fire_auxiliary_score as archive


def prepare():
    init()
    from scripts import fire_lens_detect as lens
    require((lens.pair.primary.digest,lens.pair.secondary.digest)==(PRIMARY,SECONDARY),'Wrong model')


def predict(root,entry):
    from PIL import Image
    from scripts import fire_lens_detect as lens
    from generic_agents.smoke_detector import _decode
    from scripts.fire_clip_probe import response
    name,key=entry
    path=(root/name).resolve()
    require(path.is_relative_to(root),'Invalid path')
    raw=checked(path,key)
    with Image.open(BytesIO(raw)) as img:
        rgb=img.convert('RGB')
        rgb.thumbnail((1280,720))
        buf=BytesIO()
        rgb.save(buf,format='JPEG',quality=72,optimize=False)
    raw=buf.getvalue()
    image=_decode(raw)
    p,a=lens.pair.primary(image)
    q,b=lens.pair.secondary(image)
    row=dict(key=key,jpeg=sha256(raw).hexdigest(),frame=0,primary=p,box=a,secondary=q,secondary_box=b)
    if candidate([row]):
        score,box=response(image)
        row['extra']=dict(primary=score,box=box)
    return row


def block(job):
    root,out,plan,offset,entries=job
    path=out/f'{offset:05}.json'
    record=path.with_suffix('.sha')
    if record.exists():
        digest=record.read_text()
        value=json.loads(checked(path,digest))
        require(value['plan']==plan and [v['key'] for v in value['rows']]==[k for _,k in entries],
                'Changed checkpoint')
    else:
        rows=[predict(root,v) for v in entries]
        digest=save(path,dict(plan=plan,rows=rows))
        save_receipt(record,digest)
    return path.name,digest


def run(root,out):
    import PIL
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    rows=read(root/archive.archive.HOME/'frames.json',archive.FRAMES)['rows']
    entries=[(v['file'],v['key']) for v in rows]
    require(len({k for _,k in entries})==len(entries)==12685,'Different historical archive')
    plan=save(out/'plan.json',dict(images=entries,policy=POLICY,pillow=PIL.__version__,
              source=archive.FRAMES,models=[PRIMARY,SECONDARY],provider=os.environ['GA_SMOKE_PROVIDER']))
    jobs=[(root,out,plan,i,entries[i:i+80]) for i in range(0,len(entries),80)]
    with ProcessPoolExecutor(max_workers=3,initializer=prepare) as pool:
        parts={}
        for i,(name,digest) in enumerate(pool.map(block,jobs),1):
            parts[name]=digest
            if i%10==0:
                print(i,len(jobs),flush=True)
    print(save(out/'sealed.json',dict(plan=plan,parts=parts)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
