"""Private, read-only comparison of conflicting early prompts on previously opened recordings."""
from datetime import datetime,timezone
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
import os
import re

from scripts import fire_matched_background as data, fire_peak_score as score, fire_tube_boxes as photos
from scripts.fire_cite_origin_check import EVIDENCE
from scripts.fire_semantic_inputs import digest,load,require,store

METHODS = {'existing':'在用方案','early':'单帧补充','first_change':'等间隔复核'}
STATUS = {'position_supported':'前后位置吻合','low_overlap':'前后重叠不足','unregistered':'无法确认前后位置',
          'missing_label':'前帧或首烟帧缺框'}
HEADING = {'gained':'单帧提示与首烟同刻','lost':'单帧提示提前','other':'等间隔复核仍提前'}


def classify(first,left,right,boxes):
    require(left<right and first<right,'Not an early exposure')
    if first<left:
        return '早于最后无烟判读'
    if first>left:
        return '在两次人工判读之间'
    return '无烟判读与烟框冲突' if boxes else '无烟判读当帧缺框'


def inspect(root,old,out,token):
    from PIL import Image
    clock = score.clock
    report = load(out/'results.json',token)
    frozen = load(old/'comparison.json',data.OLD)
    require(report['reference']==data.OLD and report['results']['early']==frozen['results']['early']
            and report['results']['existing']==frozen['results']['existing'],'Mismatched comparison')
    changed = frozen['differences']['early']['events']
    events = {k:s for s,ids in changed.items() for k in ids}
    earlier = {k for k,row in report['results']['first_change']['events'].items()
               if row['common_premature'] and not report['results']['existing']['events'][k]['common_premature']}
    for k in sorted(earlier):
        events.setdefault(k,'other')
    raw = root/'首烟与连续值守实测-0130/人工核验'
    records = load(root/'首烟分歧与原图复核-0214/evidence.json',EVIDENCE)['records']
    tables = clock.opened(raw)
    labels = clock.annotations(root/'同机位连续观测与火场时延-0213/端点标注',tables)
    groups = []
    for identity,state in sorted(events.items(),key=lambda p:['lost','gained','other'].index(p[1])):
        rows = {k:report['results'][k]['events'][identity] for k in METHODS}
        require(rows['existing']['common_located']==(state=='lost')
                and rows['early']['common_located']==(state=='gained'),'Incorrect event direction')
        scenes = []
        for key,ref in records.items():
            if ref['identity']!=identity:
                continue
            record,images,votes,_ = tables[key]
            left,right = [record['human'][s] for s in ('L','R')]
            times = [f['epoch'] for f in record['frames']]
            require(right-left in (60,120) and ref['camera']==record['camera'],
                    'Different camera dispute')
            frames = []
            for dt in (-120,-60,0,60,120):
                pos = times.index(right+dt)
                picture = images[pos]
                file,sha = picture['file'],picture['sha256']
                require(re.fullmatch('[a-f0-9]{64}[.]jpg',file) and sha==votes[pos]['sha256'],
                        'Untrusted frame')
                with Image.open(BytesIO(photos.read(raw,dict(file=file,sha=sha)))) as image:
                    size = image.size
                    require(image.format=='JPEG' and image.getexif().get(274,1)==1,'Unexpected orientation')
                side = {left:'L',right:'R'}.get(times[pos])
                if left<times[pos]<right:
                    side = 'middle'
                boxes = []
                if side:
                    sample = ref['observations'][side]
                    boxes = sample['boxes'] if side=='middle' else labels[key][side]
                    require(sample['at']==times[pos] and sample['sha']==sha and sample['file']==file
                            and sample['boxes']==boxes and (side!='R' or len(boxes)==1),'Changed reference frame')
                prompts = {}
                for method in ('early','first_change'):
                    selected = report['results'][method]['extra'].get(f'camera/{key}/{pos}')
                    if selected and rows[method]['first']==times[pos]:
                        reason = classify(times[pos],left,right,boxes) if times[pos]<right else None
                        prompts[method] = dict(box=selected['box'],reason=reason,iou=max(
                            (score.iou(selected['box'],b) for b in boxes),default=None))
                frames.append(dict(at=times[pos],offset=dt,file=file,sha=sha,size=size,side=side,
                                   boxes=boxes,prompts=prompts))
            require(len({f['size'] for f in frames})==1,'Changed image geometry')
            scenes.append(dict(camera=record['camera'],frames=frames,direct=ref['direct']['status'],
                               chain=ref['chain'],relative_origin=ref['origin']-left))
        require(len(scenes)==rows['existing']['views'],'Missing second view')
        hits = [f for s in scenes for f in s['frames'] if 'early' in f['prompts']]
        require(len(hits)==1 and (state=='other' or hits[0]['offset']==(-60 if state=='lost' else 0)),
                'Incorrect first prompt')
        extra = [f['prompts']['first_change'] for s in scenes for f in s['frames']
                 if 'first_change' in f['prompts'] and f['offset']<0]
        require(len(extra)==int(identity in earlier),'Missing or tied early prompt')
        groups.append(dict(event=identity,state=state,scenes=scenes,rows=rows,early=extra))
    require(len(earlier)==3 and len(groups)==7 and sum(len(g['scenes']) for g in groups)==9,
            'Different review group')
    return raw,groups


def tile(frame,x,y,base):
    w,h = frame['size']
    file = base+frame['file']
    dt = frame['offset']
    title = {-120:'前 2 分钟',-60:'前 1 分钟',0:'首次判读见烟',60:'后 1 分钟',120:'后 2 分钟'}[dt]
    if frame['side']=='L':
        title = '判无烟 · '+('有烟框' if frame['boxes'] else '缺框')
    elif frame['side']=='middle':
        title = '判读区间内'
    time = datetime.fromtimestamp(frame['at'],timezone.utc).strftime('%H:%M:%S')
    boxes = [('reference',b) for b in frame['boxes']]
    names = []
    for key,item in frame['prompts'].items():
        if ('prompt',item['box']) not in boxes:
            boxes.append(('prompt',item['box']))
        names.append('单帧' if key=='early' else '等间隔')
    badges = '<em>'+'、'.join(names)+'提示</em>' if names else ''
    outlines = ''.join(f'<rect class="{tag}" x="{l}" y="{t}" width="{r-l}" height="{b-t}"/>'
                       for tag,(l,t,r,b) in boxes)
    return f"""<a href="{file}" target="_blank" rel="noopener">
      <svg role="img" aria-label="{title}" viewBox="{x} {y} .075 .075" preserveAspectRatio="none"
           style="aspect-ratio:{w}/{h}">
        <image href="{file}" width="1" height="1" preserveAspectRatio="none"/>{outlines}
      </svg><span>{title}</span><time>{time}</time>{badges}</a>"""


def render(raw,out,groups):
    base = quote(os.path.relpath(raw/'frames',out))+'/'
    panels = []
    for i,g in enumerate(groups,1):
        tags = []
        for key,title in METHODS.items():
            row = g['rows'][key]
            delta = row['lag_s']['from_first_smoke']
            when = '同刻' if not delta else f'{"提前" if delta<0 else "晚到"} {abs(delta)} 秒'
            tags.append(f'<span>{title} <strong>{when}</strong></span>')
        heading = HEADING[g['state']]
        if g['early']:
            heading += ' · '+g['early'][0]['reason']
        panels.append(f'<section><div><h2>{i:02d}　{heading}</h2>{"".join(tags)}</div>')
        for scene in g['scenes']:
            frames = scene['frames']
            day = datetime.fromtimestamp(frames[2]['at'],timezone.utc).strftime('%Y-%m-%d')
            l,t,r,b = frames[2]['boxes'][0]
            x,y = (max(0,min(.925,center-.0375)) for center in ((l+r)/2,(t+b)/2))
            overlap = [METHODS[k]+('缺当帧原框' if v['iou'] is None else f"交并比 {v['iou']:.3f}")
                       for f in frames for k,v in f['prompts'].items()]
            info = '　'+'　'.join(overlap or ['另一机位先提示'])
            status = STATUS[scene['direct']]
            panels.append(f'<p>{day}　{escape(scene["camera"])}　{status}{info}</p><article>'+
                          ''.join(tile(f,x,y,base) for f in frames)+'</article>')
        panels.append('</section>')
    return PAGE+''.join(panels)+'</main>'


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src file:; style-src 'unsafe-inline'">
<title>首烟时刻核对</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#172f3e;font:15px/1.5 system-ui,sans-serif}
main,header,body>label{max-width:1440px;margin:auto;padding:0 20px}header{margin-top:16px}
h1,h2,p{margin:6px 0}h1{font-size:24px}h2{font-size:18px;margin-right:auto}
section{margin:16px 0;background:white;padding:14px 18px;border:1px solid #d6e1e8;border-radius:12px}
div{display:flex;align-items:center;gap:8px;flex-wrap:wrap}div span{background:#e8f1f6;padding:5px 9px;border-radius:5px}
p{color:#485e6d}article{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px}
a{color:#162d38;text-decoration:none;text-align:center}a:hover{color:#0057ae}svg{width:100%;display:block}
a span,time{display:block}time{font-size:13px;color:#50606a;font-variant-numeric:tabular-nums}
em{background:#fff2d0;color:#754300;border-radius:5px;padding:2px 8px;font-size:13px;font-style:normal}
rect{stroke:#38efdf;stroke-width:2;vector-effect:non-scaling-stroke;fill:none}
.prompt{stroke:#ffce47;stroke-dasharray:5 3}#bare:checked~main rect{display:none}
label{cursor:pointer}body>input{margin-left:max(20px,calc((100vw - 1400px)/2));accent-color:#09675d}
@media(max-width:860px){article{grid-template-columns:repeat(2,1fr)}main,header{padding:0 10px}section{padding:10px}}
</style>
<header><h1>首烟时刻核对</h1>
<p>7 起火情 · 9 个视角　前 5 起是单帧方案改变首报得分的事件，后 2 起补充核对提前提示。保留原判读。</p>
<p>青色为资料原框，黄色虚线为新增首报。时间差按事件计算，图片按各自机位首次见烟排列。点图查看原图，时间为 UTC。</p></header>
<input id="bare" type="checkbox"><label for="bare">隐藏标记</label><main>"""


if __name__=='__main__':
    p = data.parser()
    p.add_argument('--results',required=True)
    args = p.parse_args()
    root,_,_,_,old,out = data.paths(args)
    raw,groups = inspect(root,old,out,args.results)
    page = render(raw,out,groups).encode()
    dest = out/'首烟时刻核对.html'
    if dest.exists():
        require(dest.read_bytes()==page,'Review already exists')
    else:
        with dest.open('xb') as stream:
            stream.write(page)
    print('audit',store(out/'audit.json',dict(results=args.results,groups=groups,source=EVIDENCE,
        code=digest(Path(__file__).read_bytes()),page=digest(page),training=False,labels_changed=False)))
