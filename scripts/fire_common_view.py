"""Local side-by-side review with actual prior images. No external dependencies."""
from datetime import datetime
import json
import os
from tempfile import NamedTemporaryFile

from scripts.fire_feature_gallery import site

NAMES = dict(base='原双模型',sensitive='高敏检测',paired='交叉核对',verified='时序复核',
             temporal='时序特征',dense='中心定位')


def render(data):
    rows = []
    for group in data['groups']:
        key = group['group']
        date = datetime.strptime(key[:8],'%Y%m%d')
        rows.append(dict(title=date.strftime('%Y-%m-%d')+'　'+site(key),state=group['state'],
                         frames=[{k:r[k] for k in ('seconds','size','signals','truth','src','previous')}
                                 for r in group['frames']]))
    encoded = json.dumps(dict(rows=rows,names=NAMES),ensure_ascii=False,allow_nan=False)
    return PAGE.replace('/*local*/',encoded.replace('<',r'\u003c'))


def publish(home,data):
    view = home/'首分钟共同漏检核对.html'
    with NamedTemporaryFile(dir=home,delete=False) as stream:
        temp = stream.name
        stream.write(render(data).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp,view)


PAGE = r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src file: 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>首分钟烟羽核对</title>
<style>
*{box-sizing:border-box}body{margin:auto;max-width:1440px;background:#eff3f6;color:#163332;font:15px/1.55 system-ui,sans-serif}
header,main{padding:14px 3vw}h1,h2,p{margin:0}h1{font-size:23px}h2{font-size:16px}
p,small{color:#54686b;font-size:13px}nav,.bar,.time{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:9px}
button,select{font:inherit;font-size:14px;cursor:pointer;border:1px solid #cad8d8;border-radius:7px;padding:6px 10px;background:white;color:#26443e}
[aria-pressed=true]{background:#11584e;color:white;border-color:#11584e}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(500px,100%),1fr));gap:15px;padding-top:2px}
article{border:1px solid #dce6e8;background:white;border-radius:11px;padding:12px;min-width:0}
.photos{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.shot{display:block;overflow:hidden;position:relative;background:#262f3a;aspect-ratio:1.58;isolation:isolate;border-radius:5px}
.shot img{position:absolute;display:block;max-width:none}
.shot i{position:absolute;border:2px solid #ffce4d;box-shadow:0 0 0 1px #0007}
.shot i.signal{border-color:#3df5fe;border-style:dashed}
.shot:focus-visible{outline:3px solid #098775}
.time{justify-content:space-between;margin:8px 0 4px;font-size:13px;font-variant-numeric:tabular-nums}
.tags{display:flex;gap:4px;flex-wrap:wrap;margin-top:6px}
.tags span{border-radius:4px;color:#4d5f68;padding:1px 5px;background:#edf1f4;font-size:12px}.tags .yes{color:#00644e;background:#d9f3e8}
.tags .no{color:#854206;background:#ffebd1}
@media(max-width:460px){.shot{aspect-ratio:1.2}h2{font-size:14px}article{padding:9px}}
</style>
<header><h1>首分钟烟羽核对</h1><p>HPWREN 历史原片 · 按日期和机位分组。点击画面查看原图。</p>
<nav id="tabs"></nav><div class="bar"><button id="marks"></button><select id="model" aria-label="对照方案"></select>
<small>黄框为档案标注，蓝色虚线为所选方案提示</small></div></header><main></main>
<script>
const {rows,names}=/*local*/;
const el=(tag,value)=>{const e=document.createElement(tag);if(value!==undefined)e.textContent=value;return e};
const get=s=>document.querySelector(s);
const kinds={silent:'都没提示',overlap:'位置有偏差',elsewhere:'提示在别处',hit:'至少一种定位正确',all:'全部'};
const tabs=get('#tabs'),select=get('#model'),marks=get('#marks'),main=get('main');
for(const [k,v] of Object.entries(names))select.add(new Option(v,k));
const inTab=k=>rows.filter(r=>k==='all'||r.state===k);
const options=()=>new URLSearchParams(location.hash.slice(1));
function set(patch){const p=options();for(const k in patch)p.set(k,patch[k]);location.hash=p.toString()}
for(const [k,name] of Object.entries(kinds)){
 const btn=el('button',name+' '+inTab(k).length);btn.dataset.key=k;btn.onclick=()=>set({view:k});tabs.append(btn)
}
select.onchange=()=>set({method:select.value});
marks.onclick=()=>set({marks:options().get('marks')==='off'?'on':'off'});
function score(a,b){
 const iw=Math.max(0,Math.min(a[2],b[2])-Math.max(a[0],b[0])),ih=Math.max(0,Math.min(a[3],b[3])-Math.max(a[1],b[1]));
 const area=x=>(x[2]-x[0])*(x[3]-x[1]);return iw*ih/(area(a)+area(b)-iw*ih)
}
function shot(row,before,show){
 if(before&&!row.previous)return el('small','没有可比前片');
 const link=el('a'),img=el('img'),url=before?row.previous.src:row.src;
 link.href=url;link.target='_blank';link.rel='noopener';link.className='shot';const [w,h]=row.size;
 const [u,v,r,b]=row.truth[0],ratio=matchMedia('(max-width:460px)').matches?1.2:1.58;
 const dx=Math.min(1,ratio*h/w,Math.max(.092,2.35*(r-u),2.35*(b-v)*ratio*h/w)),dy=dx*w/h/ratio;
 const x=Math.min(1-dx,Math.max(0,(u+r-dx)/2)),y=Math.min(1-dy,Math.max(0,(v+b-dy)/2));
 function place(e,a,c,width,height){Object.assign(e.style,{left:100*(a-x)/dx+'%',top:100*(c-y)/dy+'%',width:100*width/dx+'%',height:100*height/dy+'%'});link.append(e)}
 img.alt=before?'前一时刻原图':'当前时刻原图';img.src=url;place(img,0,0,1,1);
 if(show&&!before){
  for(const box of row.truth.concat([row.signals[select.value]])){
    if(!box)continue;const i=el('i');if(box===row.signals[select.value])i.className='signal';
    place(i,box[0],box[1],box[2]-box[0],box[3]-box[1])
  }
 }
 return link
}
function render(){
 const p=options(),key=Object.hasOwn(kinds,p.get('view'))?p.get('view'):'silent',show=p.get('marks')!=='off';
 select.value=Object.hasOwn(names,p.get('method'))?p.get('method'):'verified';
 marks.textContent=show?'隐藏标记':'显示标记';
 for(const b of tabs.children)b.setAttribute('aria-pressed',String(b.dataset.key===key));
 main.replaceChildren();
 for(const group of inTab(key)){
  const article=el('article');article.append(el('h2',group.title));
  for(const row of group.frames){
    const time=el('div'),photos=el('div'),tags=el('div');time.className='time';photos.className='photos';tags.className='tags';
    time.append(el('span',row.previous?row.previous.ago+' 秒前':'前片缺失'),el('b','档案起点 +'+row.seconds+' 秒'));
    photos.append(shot(row,true,show),shot(row,false,show));
    let any=false;
    for(const [k,box] of Object.entries(row.signals)){
      if(!box)continue;any=true;
      const best=Math.max(...row.truth.map(t=>score(t,box)));
      const tag=el('span',names[k]+' · '+(best>=.5?'命中':best>0?'偏移':'别处'));
      tag.className=best>=.5?'yes':'no';tags.append(tag)
    }
    if(!any)tags.append(el('span','六种方案均未提示'));
    article.append(time,photos,tags)
  }
  main.append(article)
 }
}
addEventListener('hashchange',render);matchMedia('(max-width:460px)').addEventListener('change',render);render();
</script></html>"""
