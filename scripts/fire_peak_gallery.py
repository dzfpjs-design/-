"""Build an offline, read-only inspection page alongside the private archive."""
import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from scripts import fire_peak_results as results
from scripts.fire_onset import require,read,fingerprint

MEASURED = '032958d9d267c92c57dda2964302df275050cac48cda0446e180c424d155dd30'
NAMES = {'alarm':'主告警','base':'告警与常规补查','secondary_only':'辅助检测',
         'motion':'增加时序检测','isolation':'增加局部对比','patch':'增加小图复核','joint':'增加联合复核'}


def export(root):
    dest = root/results.transfer.OUTPUT
    summary = read(dest/'measured.json',MEASURED)['results']
    rows = results.join(root)
    require(results.analyze(rows)==summary,'Changed evaluation')
    items = []
    source = (root/results.transfer.COLLECTION).resolve()
    for row in rows:
        path = (source/row['file']).resolve()
        require(path.is_relative_to(source) and fingerprint(path.read_bytes())==row['digest'],'Photo changed')
        offers = {}
        for key in NAMES:
            box = results.signal(row,key)
            if box and (key in ('base','secondary_only') or not row['base']):
                ratio,center = results.quality(box,row['truth'])
                offers[key] = [box,ratio,center]
        items.append(dict(f=os.path.relpath(path,dest),s=row['site'].removeprefix('awf_'),
            g=row['group'],t=row['time'].replace('T',' '),a=row['truth'],p=offers,alarm=row['alarm'],
            h=row['state'],test=row['split']=='test',early=row['length']>6 and row['offset'] is not None
            and 0<=row['offset']<=60,static=row['static']))
    payload = json.dumps([NAMES,items],separators=(',',':'),ensure_ascii=False,allow_nan=False)
    body = PAGE.replace('/*PAYLOAD*/',payload.replace('<',r'\u003c')).encode()
    target = dest/'烟雾定位复核.html'
    with NamedTemporaryFile(dir=dest,delete=False) as output:
        output.write(body)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name,target)
    print(len(items),fingerprint(body))


PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>林火监控 · 烟雾定位复核</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101921;color:#f4f8fa;font:14px/1.45 -apple-system,"PingFang SC",sans-serif}
main{max-width:1490px;display:flex;flex-direction:column;height:100dvh;margin:auto;padding:16px 22px;gap:12px}
h1{font-size:21px;margin:0}b,button{font-weight:600}
header,nav,section,footer,.tools,.meta{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,footer,section{justify-content:space-between}
select,button{height:35px;background:#22323f;border:1px solid #435460;border-radius:7px;padding:0 10px;
font:inherit;color:inherit;cursor:pointer}button:hover,select:hover{background:#304558}
button:disabled{opacity:.36;cursor:default}button[aria-pressed=true]{background:#bcf1df;color:#10352b}
#hint,small,footer{font-size:13px;color:#b3c6d4}#score{font-variant-numeric:tabular-nums}
#stage{position:relative;flex:1;min-height:220px;background:#090e12;border-radius:10px;overflow:hidden;display:grid;place-items:center}
#photo{width:100%;height:100%;position:absolute;inset:0}#stage[data-error]::after{content:attr(data-error);color:#cee0eb}
#stage[data-error] svg{visibility:hidden}rect{fill:none;stroke-width:2.6px;vector-effect:non-scaling-stroke}
#counter{font-variant-numeric:tabular-nums;min-width:87px;text-align:center}
#status{font-size:15px;font-weight:600;color:#b4f5de}#truth{stroke:#4ef8a3;stroke-dasharray:7 4}
#model{stroke:#ffad49}.green{color:#4ef8a3}.gold{color:#ffad49}label{cursor:pointer}
input{accent-color:#79dfba;vertical-align:middle}button:focus-visible,select:focus-visible{outline:3px solid #aef}
@media(max-width:950px){main{padding:10px;gap:7px}nav,section,header,footer,.tools{gap:6px}button,select{padding:0 6px;height:32px}h1{font-size:18px}#hint,small,footer{font-size:12px}}
</style>
<main>
<header><h1>烟雾定位复核</h1><span id="hint">ALERTWildfire 公开影像　·　仅按原有标注核对位置</span></header>
<nav>
<select id="method" aria-label="识别方式"></select>
<select id="scope" aria-label="样本范围">
<option value="all">全部影像</option><option value="early">长序列首标后 60 秒</option>
<option value="test">原发布方测试分区</option><option value="unique">排除静态库同名图</option>
<option value="ok">时序资料可用</option></select>
<select id="filter" aria-label="定位结果">
<option value="added">常规未提示，另有定位</option><option value="hit">位置吻合</option>
<option value="off">位置偏差</option><option value="miss">有标注，未提示</option>
<option value="none">缺少标注</option><option value="all">全部结果</option></select>
<select id="site" aria-label="机位"><option value="">全部机位</option></select>
</nav>
<section><b id="score"></b><div class="tools">
<label class="green"><input type="checkbox" id="showtruth" checked>原标注</label>
<label class="gold"><input type="checkbox" id="showmodel" checked>识别框</label>
<button id="zoom" aria-pressed="false">放大疑点</button>
</div></section>
<div id="stage"><svg id="photo" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="监控画面和烟雾位置">
<image id="image" width="1280" height="720"/><g id="model"></g><g id="truth"></g></svg></div>
<section><div class="meta"><b id="camera"></b><time id="time"></time><span id="status"></span></div>
<div class="tools"><button id="prev">上一张</button><span id="counter"></span><button id="next">下一张</button>
<button id="jump">下一段</button></div></section>
<footer><span>位置吻合按两框交并比至少 50% 计算。首标时间不代表开始冒烟时间。</span>
<span>Wildfires2025 · Apache 2.0　｜　← → 切换画面</span></footer></main>
<script>
const [methods,rows]=/*PAYLOAD*/;
const el=id=>document.getElementById(id),sel=id=>el(id).value;
const opts=(id,choices)=>choices.forEach(([k,s])=>el(id).add(new Option(s,k)));
opts("method",Object.entries(methods));el("method").value="secondary_only";
opts("site",[...new Set(rows.map(r=>r.s))].sort().map(s=>[s,s.replace(/^(nvseismolab_|axis-)/,'')]));
const predict=r=>{
 let m=sel('method');
 if(m==='alarm')return r.alarm?r.p.base:null;
 if(m==='secondary_only')return r.p[m];
 return r.p.base||r.p[m]
};
let selected=[],cursor=0,zoomed=false;
const match=(r,p)=>!r.a.length?'none':!p?'miss':p[1]>=.5?'hit':'off';
function update(keep=false){
 const prev=keep?selected[cursor]:null;
 const scope=sel('scope'),mode=sel('filter'),site=sel('site');
 const scopeRows=rows.filter(r=>(!site||site===r.s)&&({all:true,test:r.test,unique:!r.static,early:r.early,ok:r.h==='ok'})[scope]);
 let marked=0,correct=0;
 selected=scopeRows.filter(r=>{
   let p=predict(r),cat=match(r,p);
   if(r.a.length)marked++;
   if(cat==='hit')correct++;
   return mode==='all'||mode===cat||(mode==='added'&&!r.p.base&&cat==='hit')
 });
 el('score').textContent='位置吻合 '+correct.toLocaleString()+' / '+marked.toLocaleString()+' 张有标注画面';
 cursor=Math.max(0,selected.indexOf(prev));draw()
}
function rect(id,boxes){
 let g=el(id);g.replaceChildren();
 for(const [x,y,u,v] of boxes){
   let r=document.createElementNS('http://www.w3.org/2000/svg','rect');
   Object.entries({x:x*1280,y:y*720,width:(u-x)*1280,height:(v-y)*720}).forEach(([k,val])=>r.setAttribute(k,val));
   g.appendChild(r)
 }
}
function draw(){
 const r=selected[cursor],stage=el('stage'),img=el('image');
 el('prev').disabled=cursor<=0;el('next').disabled=cursor+1>=selected.length;
 el('jump').disabled=!r||selected.at(-1).g===r.g;
 el('counter').textContent=(r?cursor+1:0)+' / '+selected.length;
 if(!r){
   stage.dataset.error='没有符合条件的画面，请调整筛选范围';
   for(const k of ['camera','time','status'])el(k).textContent='';
   el('zoom').disabled=true;img.removeAttribute('href');return
 }
 const p=predict(r),state=match(r,p);
 const boxes=r.a.concat(p?[p[0]]:[]);
 el('camera').textContent=r.s.replace(/^(nvseismolab_|axis-)/,'');el('time').textContent=r.t;
 el('status').textContent=({none:'缺少标注，未计分',hit:'位置吻合',off:'位置偏差',miss:'未提示'})[state]
   +(p&&r.a.length?' · 重叠 '+(p[1]*100).toFixed(1)+'%':'');
 if(!['base','alarm','secondary_only'].includes(sel('method'))&&r.h!=='ok')
   el('status').textContent+=r.h==='history'?' · 缺少前序画面':' · 画面未对齐';
 el('zoom').disabled=!boxes.length;
 el('zoom').setAttribute('aria-pressed',String(zoomed&&!!boxes.length));
 el('zoom').textContent=zoomed&&boxes.length?'恢复全图':'放大疑点';
 let viewport=[0,0,1280,720];
 if(zoomed&&boxes.length){
   let x=Math.min(...boxes.map(b=>b[0])),y=Math.min(...boxes.map(b=>b[1])),
       u=Math.max(...boxes.map(b=>b[2])),v=Math.max(...boxes.map(b=>b[3]));
   let f=Math.min(1,Math.max(.15,1.6*(u-x),1.6*(v-y)));
   viewport=[1280*Math.min(1-f,Math.max(0,(x+u-f)/2)),720*Math.min(1-f,Math.max(0,(y+v-f)/2)),1280*f,720*f]
 }
 el('photo').setAttribute('viewBox',viewport.join(' '));
 rect('truth',el('showtruth').checked?r.a:[]);rect('model',p&&el('showmodel').checked?[p[0]]:[]);
 if(img.getAttribute('href')!==r.f){
    stage.dataset.error='正在读取原图';
    img.onload=()=>{if(img.getAttribute('href')===r.f)delete stage.dataset.error};
    img.onerror=()=>{if(img.getAttribute('href')===r.f)stage.dataset.error='无法读取原图，请检查本地影像目录'};
    img.setAttribute('href',r.f)
 }
}
for(const id of ['site','filter','scope','method'])el(id).onchange=()=>{
 if(id==='method'&&sel('filter')==='added')el('filter').value='all';
 update(true)
};
for(const id of ['showtruth','showmodel'])el(id).onchange=draw;
el('prev').onclick=()=>{if(cursor>0){cursor--;draw()}};
el('next').onclick=()=>{if(cursor+1<selected.length){cursor++;draw()}};
el('jump').onclick=()=>{const i=selected.findIndex((r,j)=>j>cursor&&r.g!==selected[cursor].g);if(i>=0){cursor=i;draw()}};
el('zoom').onclick=()=>{zoomed=!zoomed;draw()};
document.addEventListener('keydown',e=>{if(['SELECT','INPUT'].includes(e.target.tagName))return;
 if(e.key==='ArrowRight')el('next').click();if(e.key==='ArrowLeft')el('prev').click()});
update();
</script></html>"""


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    export(cli.parse_args().root.resolve())
