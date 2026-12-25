"""Render private, read-only evidence of every new onset match and confirmed clear-video prompt."""
import argparse
from base64 import b64encode
from html import escape
import os
from pathlib import Path

from scripts import fire_semantic_local as local, fire_semantic_probe as probe
from scripts import fire_semantic_transfer as transfer, fire_semantic_score as score
from scripts.fire_semantic_inputs import digest,load,require
from scripts.fire_stream_gaps import iou

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f6f6;color:#163a37;
font:16px/1.6 system-ui,"PingFang SC",sans-serif}main{max-width:1130px;padding:26px;margin:auto}
h1{font-size:clamp(24px,4vw,34px);margin:4px 0}p{margin:5px 0 14px;color:#475f65}
section{border:1px solid #d5e4df;border-radius:16px;padding:18px;background:white;margin:20px 0}
section.warn{border-color:#ebbfac}h2{font-size:19px;margin:0 0 6px}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
figure{margin:0}figcaption,footer,summary{font-size:14px}
svg{display:block;width:100%;background:#132726;border-radius:8px;margin-top:7px}
summary{cursor:pointer;padding:12px 0;color:#065b60}summary:focus-visible{outline:2px solid #126c72}
details svg{margin:4px auto;max-height:65vh}strong{color:#007151}.warn strong{color:#9a3a13}
@media(max-width:660px){main{padding:14px}section{padding:12px}.pair{grid-template-columns:1fr}}
"""


def raw_picture(root,work,request,bank):
    from PIL import Image
    from io import BytesIO
    raw = local.read(root,work,request)
    with Image.open(BytesIO(raw)) as photo:
        require(photo.format=='JPEG' and 0<photo.width*photo.height<=32_000_000,'Invalid photo')
        w,h = photo.size
    name = 'p'+request['sha']
    bank[name] = (f'<image id="{name}" width="{w}" height="{h}" '
                  f'href="data:image/jpeg;base64,{b64encode(raw).decode()}"/>')
    return name,w,h


def figure(pic, caption, box=None, zoom=False):
    name,w,h = pic
    x,y,r,b = local.window(box,w,h,10) if zoom else (0,0,w,h)
    mark = ''
    if box:
        a,c,u,v = box
        mark = (f'<rect x="{a*w}" y="{c*h}" width="{(u-a)*w}" height="{(v-c)*h}" '
                'fill="none" stroke="#ffdb42" stroke-width="2" vector-effect="non-scaling-stroke"/>')
    return (f'<figure><figcaption>{escape(caption)}</figcaption>'
            f'<svg role="img" aria-label="{escape(caption)}" viewBox="{x} {y} {r-x} {b-y}">'
            f'<use href="#{name}"/>{mark}</svg></figure>')


def render(root,work,seal):
    cases,requests,_ = transfer.sets(root,work)
    meta = score.annotations(root,cases,requests)
    record = load(work/'transfer-result.json',seal)
    require(record['reference']==probe.LABEL and record['boundary']==score.BOUNDARY,'Wrong result scope')
    index = load(work/'transfer/index.json',record['seal'])
    require(index['head']==record['head'],'Wrong result head')
    predictions = {}
    for file,pin in index['files'].items():
        require(Path(file).name==file,'Unexpected part')
        part = load(work/'transfer'/file,pin)
        require(part['head']==index['head'] and predictions.keys().isdisjoint(part['scores']),'Mixed scores')
        predictions.update(part['scores'])
    require(predictions.keys()=={k for k,v in requests.items() if v['crop']},'Missing proposals')
    cards,bank = [],{}
    for k,rows in cases.items():
        if not k.startswith('camera/'):
            continue
        smoke = k in meta
        if smoke:
            require(k in record['local']['detail'],'Missing onset')
        for i,r in enumerate(rows):
            if r['temporal'] or predictions.get(r['id'],0.)<=local.RULE['cutoff']:
                continue
            box = requests[r['id']]['crop']
            require(box and r['primary']>=local.RULE['proposal'],'No detector region')
            if smoke:
                if r['onset']!=0 or not any(iou(box,t)>=.5 for t in meta[k]['refs']):
                    continue
                detail = record['local']['detail'][k]['methods']['temporal_plus']
                earlier = detail['prior']
                text = '此前已有提示，不能计作首次发现。' if earlier else '此前未提示。'
                if r['before']>60:
                    text += '两次拍摄相隔超过一分钟，无法确定发现时延。'
                previous, = [v for v in rows if v['before']==0]
            else:
                require(r['onset'] is None,'Missing onset label')
                text = '这段录像经标注确认无烟。新增的提示会增加值班复核量。'
                previous = rows[i-1] if i else None
            title = '首烟位置匹配' if smoke else '无烟画面新增提示'
            current = raw_picture(root,work,requests[r['id']],bank)
            parts,zoomed = [],[]
            if previous:
                before = raw_picture(root,work,requests[previous['id']],bank)
                delta = r['stamp']-previous['stamp']
                require(delta>0,'Clock reversal')
                parts.append(figure(before,f'前一次参照画面 · {delta} 秒前'))
                zoomed.append(figure(before,'同一位置 · 此前',box,True))
            parts.append(figure(current,'当前画面 · 黄框为新增位置',box))
            zoomed.append(figure(current,'同一位置 · 当前',box,True))
            tone = '' if smoke else 'warn'
            cards.append(f'<section class="{tone}"><h2>{len(cards)+1}　<strong>{title}</strong></h2>'
                         f'<p>{text}</p><div class="pair">{"".join(parts)}</div>'
                         f'<details><summary>放大对比同一位置</summary><div class="pair">{"".join(zoomed)}'
                         '</div></details></section>')
    report = record['local']
    gained = report['changes']['temporal']['at_r_iou50']['gained']
    clear = report['clear']['methods']
    extra = clear['temporal_plus']['frames']-clear['temporal']['frames']
    require(len(cards)==gained+extra,'Incomplete illustration')
    html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>首烟定位对照</title>
<style>{STYLE}</style></head><body><svg style="display:none"><defs>{''.join(bank.values())}</defs></svg>
<main><h1>首烟定位对照</h1><p>在原有时序提示之外，局部模型补对了 {gained} 处首烟位置，
也给无烟录像增加了 {extra} 帧提示。下方列出这两类画面。首烟前的其他提示未逐帧列出。</p>
{''.join(cards)}<footer>历史录像复核 · CITE-R / PyroNear<br>Data courtesy of HPWREN,
University of California San Diego (https://www.hpwren.ucsd.edu/).
Copyright © The Regents of the University of California.</footer>
</main></body></html>"""
    out = work/'首烟对照.html'
    blob = html.encode()
    if out.exists():
        require(out.read_bytes()==blob,'Existing page differs')
    else:
        with out.open('xb') as stream:
            stream.write(blob)
    print('cards',len(cards),'pictures',len(bank),'digest',digest(blob))


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('root',type=Path)
    parser.add_argument('work',type=Path)
    parser.add_argument('--result',required=True)
    args = parser.parse_args()
    os.umask(0o077)
    render(args.root.resolve(),args.work.resolve(),args.result)
