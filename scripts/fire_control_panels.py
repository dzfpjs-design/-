"""Read-only evidence for entire control sequences, including every matched-policy prompt."""
from collections import defaultdict
from datetime import datetime,timezone
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
import argparse
import os
import re

from scripts import fire_control_truth as control, fire_tube_boxes as photos
from scripts.fire_semantic_inputs import digest, load, require, store

INDEX = '195388ea2560cc9a55547a5f6bc3e4c9507e03ec217f9d491fb1e8acdc0a60cf'


def evidence(rows):
    """Separate whole sequences. Neither missing labels nor conflicting labels are negatives."""
    hits = [i for i,item in enumerate(rows) if 'first_change' in item['picks']]
    times = [r['at'] for r in rows]
    episodes = control.score.clock.cite.negative(times,['first_change' in r['picks'] for r in rows],0)
    openings = set(episodes['episodes'])
    groups = []
    for i in hits:
        if times[i] in openings:
            groups.append([])
        groups[-1].append(i)
    conflict = any(r['source_box'] or r['boxes'] for r in rows)
    return dict(status='disputed' if conflict else 'unconfirmed',episodes=groups,
                images=[r['image'] for r in rows],negative_training=False,false_alarm_rate=False)


def viewport(boxes):
    """Keep both outlines in view even if the detected plume is much smaller."""
    x,y,u,v = zip(*boxes)
    l,t,r,b = min(x),min(y),max(u),max(v)
    require(0<=l<r<=1 and 0<=t<b<=1,'Invalid region')
    size = min(1.,max(.12,2*(r-l),2*(b-t)))
    left,top = [max(0,min(1-size,c-size/2)) for c in ((l+r)/2,(t+b)/2)]
    return left,top,size


def tile(row,folder):
    from PIL import Image
    name = row['file']
    require(re.fullmatch('[a-f0-9]{64}[.]jpg',name),'Invalid exposure link')
    buf = photos.read(folder,dict(file=name,sha=row['image']))
    with Image.open(BytesIO(buf)) as image:
        require(image.format=='JPEG' and image.getexif().get(274,1)==1,'Unexpected orientation')
        w,h = image.size
    box = row['picks']['first_change']
    left,top,size = viewport([box,*row['boxes']])
    def outline(tag,coords):
        l,t,r,b = coords
        return f'<rect class="{tag}" x="{l}" y="{t}" width="{r-l}" height="{b-t}"/>'
    zones = ''.join(outline('source',r) for r in row['boxes'])+outline('prompt',box)
    when = datetime.fromtimestamp(row['at'],timezone.utc).strftime('%H:%M:%S')
    label = '原有' if 'existing' in row['picks'] else '新增'
    overlap = row['overlaps']['first_change']
    match = '当帧缺框' if overlap is None else f'交并比 {overlap:.3f}'
    return f"""<a href="{name}" rel="noopener" target="_blank">
    <svg viewBox="{left} {top} {size} {size}" style="aspect-ratio:{w}/{h}" preserveAspectRatio="none">
    <image href="{name}" width="1" height="1" preserveAspectRatio="none"/>{zones}</svg>
    <time>{when}</time> <b>{label}</b><small>{match}</small></a>"""


def render(raw,out,index):
    rows = defaultdict(list)
    for name,v in index['targets'].items():
        boxes = index['labels'].get(name,{}).get('boxes',[])
        row = index['rows'][name]
        require(control.classify(v,boxes)==row,'Unexpected overlap')
        rows[v['scene']].append(dict(v,boxes=boxes,overlaps=row['overlaps']))
    sections,policy = [],{}
    for k,series in sorted(rows.items(),key=lambda p:min(r['at'] for r in p[1])):
        series.sort(key=lambda r:r['at'])
        rule = policy[k] = evidence(series)
        for hits in rule['episodes']:
            first = series[hits[0]]
            source = first['original'].split('/')[0]
            label = datetime.strptime(source[:8],'%Y%m%d').strftime('%Y-%m-%d')+'　机位 '+escape(source.split('_')[-1])
            original = sum('existing' in series[i]['picks'] for i in hits)
            text = f'{label}　原有 {original} 帧　新增 {len(hits)-original} 帧'
            cards = ''.join(tile(series[i],raw) for i in hits)
            sections.append(f'<section><h2>{text}</h2><div>{cards}</div></section>')
    require(len(sections)==6 and len(policy)==10 and sum(
            len(hits) for p in policy.values() for hits in p['episodes'])==50,'Different prompt burden')
    base = quote(os.path.relpath(raw/'frames',out))+'/'
    return (PAGE.replace('FOLDER',base)+''.join(sections)).encode(),policy


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>对照录像的提示核对</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src file:; style-src 'unsafe-inline'">
<base href="FOLDER">
<style>
body{background:#f4f7fa;color:#132f43;font:15px/1.5 system-ui;max-width:1320px;margin:12px auto;padding:10px}
h1{font-size:22px}h2{font-size:16px;margin:12px 0;overflow-wrap:anywhere}
section{padding:4px 16px 16px;margin:14px 0;background:white;border-radius:10px}
div{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(min(220px,100%),1fr))}
svg{width:100%;display:block;border-radius:4px;margin-bottom:3px}
rect{fill:none;stroke:#0fffc7;vector-effect:non-scaling-stroke;stroke-width:2}
.prompt{stroke:#ffcf00;stroke-dasharray:4 3}input:checked~section rect{display:none}
a{color:#173852;text-decoration:none}small{display:block;color:#395574}b{color:#07595b}
</style><h1>对照录像的提示核对</h1>
<p>6 段提示 · 50 帧。资料判读与框标注存在分歧。所有帧保留原判读，仅统计复核工作量。</p>
<input type="checkbox" id="hide"><label for="hide">隐藏标记</label>　青色为 PyroNear 烟框，黄色虚线为提示。点图查看原图，时间为 UTC。
"""


def make(root,old,out):
    replay = load(out/'controls.json',INDEX)
    raw,targets = control.inventory(root,old)
    require(targets==replay['targets'] and replay['code']==digest(Path(control.__file__).read_bytes())
            and control.acquire(raw,out/'labels',targets,False)==replay['labels'],'Control sources changed')
    html,policy = render(raw,out,replay)
    path = out/'对照录像的提示核对.html'
    if path.exists():
        require(path.read_bytes()==html,'Review page changed')
    else:
        with path.open('xb') as stream:
            stream.write(html)
    return store(out/'scope.json',dict(groups=policy,review=digest(html),archive=INDEX,
                                       code=digest(Path(__file__).read_bytes()),acceptance=False))


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for key in ('root','old','out'):
        p.add_argument(key,type=Path)
    args = p.parse_args()
    os.umask(0o077)
    print('scope',make(args.root.resolve(),args.old.resolve(),args.out.resolve()))
