"""Local SigLIP 2 image/text contrast on existing photographs, no labels or deployment."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from io import BytesIO
from time import perf_counter
import argparse
import hashlib
import json
import math
import os

from scripts.fire_semantic_inputs import load, digest, require, store

MODEL='google/siglip2-base-patch16-384'
REVISION='f775b65a79762255128c981547af89addcfe0f88'
FILES={
    'model.safetensors':'ed72c0ace85020ae610fc817c2538b9cae5a477b012a50859c60af5b3ad30857',
    'config.json':'b1b2481aa448d0cd29001bcf5244e72fa8f916dd8348bd18abf9e5533105b96c',
    'preprocessor_config.json':'fb2817d3523ca3b666c859f15320c7138416bc38ffc515e2963f78c868c51c90',
    'tokenizer.json':'cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322',
    'tokenizer_config.json':'14afe629fe4959b9e0d51e1852b8d9f7ad074f90a1a7125a4fcdd17f06e78fc8',
    'special_tokens_map.json':'baec30ea10906f16adb8c18af7a34023002c1746542612b8b41c9f09e1351351',
}
INPUT='1fcb382f820c0e18f6159c9f011857537338765325aa6fbc185438565cf083f2'
LABEL='9d7becc4dcffbe35ec5fe5c73af74f28ca91c585f0c2bee5d37a3567db327e26'
SMOKE=('a photo of wildfire smoke rising from a hillside.',
       'a photo of a thin plume of smoke rising from trees.',
       'a photo of thick smoke billowing from a fire.')
ALTERNATIVES=('a photo of low clouds drifting over hills.',
              'a photo of white clouds in a blue sky.',
              'a photo of fog covering a mountain landscape.',
              'a photo of people walking outdoors.',
              'a photo of a road with vehicles.',
              'a photo of trees and a clear landscape.')
RULES=dict(detector=.50,weak=.20,secondary=.50,margin=0.,absolute=0.,
           recheck='weak and positive on full image and local context if available',
           first='human onset R', model_release=False,acceptance=False)
BLOCK=96


def crop_rect(box,w,h):
    from generic_agents.smoke_sequence import _box
    require(_box(box) is not None and w>=1 and h>=1,'Invalid proposal')
    x,y,u,v=box
    # Retain context around the whole prediction, even by a frame edge.
    cx,cy=(x+u)*w/2,(y+v)*h/2
    side=max(min(w,h)*.25,2*(u-x)*w,2*(v-y)*h)
    left,top=max(0,min(w-side,cx-side/2)),max(0,min(h-side,cy-side/2))
    return math.floor(left),math.floor(top),min(w,math.ceil(left+side)),min(h,math.ceil(top+side))


def pixels(root,folder,item):
    import numpy as np
    from PIL import Image
    file=item['file']
    location=folder if file.startswith('@/') else root
    path=location/file.removeprefix('@/')
    require(path.resolve()==path and path.is_relative_to(location) and path.stat().st_size<32_000_000,
            'Invalid image path')
    data=path.read_bytes()
    require(digest(data)==item['sha'],'Image changed after selection')
    with Image.open(BytesIO(data)) as raw:
        require(0 < raw.width*raw.height <= 32_000_000,'Unexpected image dimensions')
        rgb=raw.convert('RGB')
    views=[rgb]
    if item['crop']:
        views.append(rgb.crop(crop_rect(item['crop'],*rgb.size)))
    return [np.asarray(im.resize((384,384),Image.Resampling.BILINEAR)) for im in views]


def encoder(folder,device):
    import torch
    from transformers import GemmaTokenizerFast, SiglipConfig, SiglipModel
    from safetensors.torch import load_file
    for file,expected in FILES.items():
        with (folder/file).open('rb') as stream:
            require(hashlib.file_digest(stream,'sha256').hexdigest()==expected,'Checkpoint mismatch: '+file)
    config=SiglipConfig.from_json_file(str(folder/'config.json'))
    model=SiglipModel(config)
    model.load_state_dict(load_file(str(folder/'model.safetensors')),strict=True)
    model.eval().to(device)
    tokenizer=GemmaTokenizerFast.from_pretrained(str(folder),local_files_only=True)
    tokens=tokenizer(list(SMOKE+ALTERNATIVES),padding='max_length',truncation=True,max_length=64,return_tensors='pt')
    with torch.inference_mode():
        # Follow the pinned tokenizer's own model_input_names. SigLIP uses
        # fixed-length padding and does not request a padding attention mask.
        text=model.get_text_features(**tokens.to(device))
        text=torch.nn.functional.normalize(text,dim=-1)
    @torch.inference_mode()
    def predict(batch):
        import numpy as np
        x=torch.from_numpy(np.stack(batch)).permute(0,3,1,2).to(device=device,dtype=torch.float32)
        features=model.get_image_features(pixel_values=x/127.5-1.)
        score=torch.nn.functional.normalize(features,dim=-1) @ text.T
        return (score*model.logit_scale.exp()+model.logit_bias).cpu().tolist()
    return predict


def run(root,work,weights,device,batch):
    import numpy as np
    import PIL
    import torch
    import transformers
    require(1<=batch<=64,'Invalid batch size')
    torch.set_num_threads(6)
    requests=load(work/'requests.json',INPUT)
    dest=work/'scores'
    dest.mkdir(exist_ok=True)
    plan=store(dest/'plan.json',dict(model=MODEL,revision=REVISION,files=FILES,input=INPUT,policy=RULES,
                prompts=SMOKE+ALTERNATIVES, versions=[torch.__version__,transformers.__version__,
                np.__version__,PIL.__version__],device=device,batch=batch,block=BLOCK,
                code=digest(Path(__file__).read_bytes())))
    print('frozen',plan,flush=True)
    predict=encoder(weights,device)
    keys=sorted(requests)
    ledger={}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0,len(keys),BLOCK):
            part=keys[start:start+BLOCK]
            file=dest/f'{start:05d}.json'
            receipt=file.with_suffix('.sha')
            if not receipt.exists():
                begin=perf_counter()
                photos=list(pool.map(lambda k:pixels(root,work,requests[k]),part))
                opened=perf_counter()
                flat=[img for group in photos for img in group]
                values=[]
                for i in range(0,len(flat),batch):
                    values.extend(predict(flat[i:i+batch]))
                require(len(values)==len(flat),'Short inference')
                end=perf_counter()
                it=iter(values)
                rows=[dict(key=key, logits=[next(it) for _ in group]) for key,group in zip(part,photos,strict=True)]
                payload=dict(plan=plan,rows=rows,read_ms=1000*(opened-begin),infer_ms=1000*(end-opened))
                if file.exists():  # Stop after a crash rather than accept a partial or unrelated result.
                    check=json.loads(file.read_bytes())
                    require(check['plan']==plan and check['rows']==rows,'Uncommitted predictions disagree')
                    payload=check
                pin=store(file,payload)
                temp=receipt.with_suffix('.pending')
                temp.write_text(pin)
                os.replace(temp,receipt)
            h=receipt.read_text()
            block=load(file,h)
            require(block['plan']==plan and [r['key'] for r in block['rows']]==part,'Stale predictions')
            ledger[file.name]=h
            if start%(BLOCK*10)==0:
                print('completed',start+len(part),len(keys),round(block['infer_ms']),flush=True)
    print('sealed',store(dest/'index.json',dict(plan=plan,files=ledger)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('root','work','weights'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--device',choices=['cpu','mps'],default='mps')
    parser.add_argument('--batch',type=int,default=16)
    args=parser.parse_args()
    os.umask(0o077)
    run(args.root.resolve(),args.work.resolve(),args.weights.resolve(),args.device,args.batch)
