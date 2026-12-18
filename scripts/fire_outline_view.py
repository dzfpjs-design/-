"""Local, read-only comparison of archived first-minute localizations."""

import argparse
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import quote

import cv2
import numpy as np

from scripts.fire_outline_peaks import HOME, clips
from scripts.fire_onset import read, require


def box(bounds):
    if bounds is not None:
        x, y, u, v = bounds
        require(0 <= x < u <= 1 and 0 <= y < v <= 1, 'Invalid image coordinates')
    return bounds


def images(root, rows):
    sources = {}
    groups = {}
    included = set()
    result = []
    for row in rows:
        part, key = row['part'], row['key']
        require(part in ('timeline', 'fresh', 'extra') and key not in included, 'Unexpected frame')
        included.add(key)
        if part not in sources:
            folder, frames = clips.dataset(root, part)
            sources[part] = folder.resolve(), {r['digest']: r for r in frames}
        folder, frames = sources[part]
        ref = frames[key]
        path = (folder / ref['file']).resolve()
        require(path.is_relative_to(folder) and path.suffix.lower() in ('.jpg', '.jpeg'), 'Bad photo path')
        require(ref['group'] == row['group'] and 0 <= row['seconds'] <= 60, 'Not a first-minute frame')
        raw = clips.maps.checked(path, key)
        decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        require(decoded is not None and list(decoded.shape[1::-1]) == ref['size'], 'Bad image geometry')
        truth = [box(b) for b in row['truth']]
        require(truth and all(truth), 'No smoke reference')
        signals = {k: box(row['signals'][k]) for k in ('base', 'rectangle', 'contour')}
        scores = {}
        for k in ('ordered', 'rectangle', 'contour'):
            p = row['scores'].get(k)
            if p:
                require(box(p['box']) and math.isfinite(p['score']), 'Bad research candidate')
                scores[k] = p['box']
        result.append(dict(src=quote(os.path.relpath(path, root / HOME)), size=ref['size'],
                           state=row.get('state'),
                           group=groups.setdefault(row['group'], len(groups) + 1), time=row['seconds'],
                           truth=truth, signals=signals, scores=scores))
    require(result, 'No frames')
    return sorted(result, key=lambda r: (r['group'], r['time']))


def generate(root, pin):
    require(re.fullmatch('[0-9a-f]{64}', pin), 'Expected the first-minute SHA-256')
    home = root / HOME
    require(home.resolve() == home, 'Unexpected output directory')
    rows = read(home / 'early.json', pin)['rows']
    payload = json.dumps(images(root, rows), allow_nan=False).replace('<', r'\u003c')
    data = PAGE.replace('__PHOTOS__', payload)
    return clips.maps.store(home / '首分钟对照.html', data.encode())


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src file:">
<title>烟雾定位 · 首分钟对照</title>
<style>
*{box-sizing:border-box}
body{height:100dvh;margin:0;background:#f1f5f7;color:#143143;font:14px/1.5 system-ui,sans-serif;
 display:flex;flex-direction:column;padding:12px 16px;gap:10px}
header,nav,footer,section,label{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
h1{font-size:18px;margin:0 auto 0 0}
button,select{background:white;padding:6px 11px;font:inherit;color:inherit;border:1px solid #bacad5;border-radius:7px;cursor:pointer}
button:disabled{opacity:.45;cursor:auto}
button[aria-pressed=true]{background:#075f60;color:white;border-color:#075f60}
nav span{color:#54697a}
#zoom{margin-left:auto}
main{position:relative;flex:1;min-height:180px;overflow:hidden;background:#111f2b;border-radius:10px 10px 0 0;color:white}
#scene,#scene img,i{position:absolute}
#scene img{width:100%;height:100%;image-orientation:none}
i{border:2px solid var(--c);outline:1px solid #101620bd;box-shadow:inset 0 0 0 1px #182027a0}
#message{position:absolute;inset:45% 0 auto;text-align:center}
#message button{color:#143143;margin-left:8px}
footer{margin-top:-10px;padding:8px 12px;border-radius:0 0 10px 10px;background:#1a3040;color:#fbfdff;gap:8px 18px}
label{gap:5px;cursor:pointer}
label:has(:disabled){color:#a8bbc8;cursor:auto}
input{margin:0;accent-color:var(--c)}
b{width:21px;border-top:3px solid var(--c)}
small{font-size:12px;color:#c2d2de}
#position{font-variant-numeric:tabular-nums}
@media(max-width:690px){body{padding:7px;font-size:13px}h1{width:100%}nav span{order:1;width:100%}
button,select{padding:6px}footer{gap:7px 12px}section{gap:5px}}
</style>
<header><h1>烟雾定位 · 首分钟对照</h1>
<section><span id="position"></span><button id="back">上一张</button>
<select aria-label="画面组与档案时间" id="jump"></select><button id="next">下一张</button></section></header>
<nav><button id="final" aria-pressed="true">按阈值回放</button>
<button id="research" aria-pressed="false">研究候选</button>
<span id="note"></span><button id="zoom">放大烟区</button></nav>
<main><div id="scene"></div><div id="message" role="status"></div></main>
<footer></footer>
<script>
const rows=__PHOTOS__;
const $=q=>document.querySelector(q);
const layers={
 truth:['参考烟区','#fbf972','solid'],base:['基础模型','#fff','dashed'],
 ordered:['时序定位','#fff','dashed'],rectangle:['外框训练','#00f6ff','solid'],
 contour:['轮廓训练','#ff658d','dashed']
};
const hiddenLayers=new Set();
let current=0,research=false,zoom=false,ready=false;
for(const [i,r] of rows.entries()){
 $('#jump').add(new Option('第 '+r.group+' 组 · 档案 +'+r.time+' 秒', i));
}

function draw(){
 const row=rows[current], scene=$('#scene'), panel=$('main');
 const [w,h]=row.size, W=panel.clientWidth, H=panel.clientHeight;
 const boxes={truth:row.truth};
 for(const [k,v] of Object.entries(research?row.scores:row.signals)) if(v) boxes[k]=[v];
 const lows=d=>Math.min(...row.truth.map(b=>b[d]));
 const highs=d=>Math.max(...row.truth.map(b=>b[d]));
 const l=lows(0), t=lows(1), r=highs(2), b=highs(3);
 const full=Math.min(W/w,H/h);
 const scale=zoom?Math.max(full,Math.min(full*12,W/((r-l)*w*2.6),H/((b-t)*h*2.6))):full;
 const shift=(size,frame,mid)=>size<=frame?(frame-size)/2:Math.max(frame-size,Math.min(0,frame/2-size*mid));
 const width=w*scale,height=h*scale,left=shift(width,W,(l+r)/2),top=shift(height,H,(b+t)/2);
 Object.assign(scene.style,{left:left+'px',top:top+'px',width:width+'px',height:height+'px'});
 scene.querySelectorAll('i').forEach(el=>el.remove());
 $('footer').replaceChildren();
 for(const k of ['truth',research?'ordered':'base','rectangle','contour']){
   const [name,color,style]=layers[k], marks=boxes[k]||[], elements=[];
   const label=document.createElement('label'), cb=document.createElement('input'), line=document.createElement('b');
   cb.type='checkbox'; cb.disabled=!marks.length; cb.checked=!cb.disabled&&!hiddenLayers.has(k);
   label.style.setProperty('--c',color); line.style.borderTopStyle=style;
   let visible=false;
   for(const [x,y,u,v] of marks){
     if(u*width+left>0 && x*width+left<W && y*height+top<H && v*height+top>0) visible=true;
     const el=document.createElement('i');
     Object.assign(el.style,{left:x*100+'%',top:y*100+'%',width:(u-x)*100+'%',height:(v-y)*100+'%',
                             borderStyle:style,display:ready?'':'none'});
     el.style.setProperty('--c',color);
     el.hidden=!cb.checked;
     scene.append(el); elements.push(el);
   }
   cb.onchange=()=>{
     if(cb.checked)hiddenLayers.delete(k);else hiddenLayers.add(k);
     elements.forEach(el=>el.hidden=!cb.checked);
   };
   label.append(cb,line,name);
   let status='';
   if(!marks.length) status=research?'无候选':'未提示';
   else if(!visible) status='局部外';
   else if(!research && ['rectangle','contour'].includes(k) && boxes.base) status='沿用基础';
   if(status){const hint=document.createElement('small');hint.textContent=status;label.append(hint)}
   $('footer').append(label);
 }
 $('#zoom').textContent=zoom?'恢复全图':'放大烟区';
 const reason={history:'历史画面不足',unstable:'画面不稳定',unaligned:'画面对齐失败'}[row.state];
 const mode=research?'未经阈值筛选，不计作报警':'优先沿用基础提示';
 $('#note').textContent=reason?mode+' · '+reason:mode;
 $('#final').setAttribute('aria-pressed',!research);
 $('#research').setAttribute('aria-pressed',research);
}

function show(i){
 if(i<0 || i>=rows.length)return;
 current=i;
 $('#jump').selectedIndex=i;
 $('#position').textContent=(i+1)+' / '+rows.length;
 $('#back').disabled=i===0; $('#next').disabled=i===rows.length-1;
 ready=false;
 const image=new Image(),row=rows[i];
 image.alt='第 '+row.group+' 组监控原片';
 $('#message').textContent='正在读取原片…';
 $('#scene').replaceChildren(image);
 image.onerror=()=>{
   if(!image.isConnected)return;
   image.hidden=true;
   $('#message').textContent='无法读取原片，请检查本地文件。';
   const retry=document.createElement('button');
   retry.textContent='重试';
   retry.onclick=()=>show(current);
   $('#message').append(retry);
 };
 image.onload=()=>{
   if(!image.isConnected)return;
   if(image.naturalWidth!==row.size[0] || image.naturalHeight!==row.size[1])return image.onerror();
   ready=true;
   $('#message').textContent='';
   draw();
 };
 image.src=row.src;
 draw();
}
$('#back').onclick=()=>show(current-1);
$('#next').onclick=()=>show(current+1);
$('#jump').onchange=e=>show(e.target.selectedIndex);
$('#final').onclick=()=>{research=false;draw()};
$('#research').onclick=()=>{research=true;draw()};
$('#zoom').onclick=()=>{zoom=!zoom;draw()};
window.addEventListener('keydown',e=>{
 if(e.target=== $('#jump'))return;
 if(e.key==='ArrowLeft')show(current-1);
 if(e.key==='ArrowRight')show(current+1);
});
new ResizeObserver(draw).observe($('main'));
show(0);
</script>
</html>"""


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--pin', required=True)
    args = parser.parse_args()
    print(generate(args.root.resolve(), args.pin))
