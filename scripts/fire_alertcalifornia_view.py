"""Local, credited, non-commercial inspection of sparse observations. No playback clock."""
from pathlib import Path
import argparse
import json
import os

from scripts import fire_alertcalifornia as trial
from scripts.fire_onset import read,require,fingerprint

RESULT='24c8b8240d12945d9b1c055cd9aace63f026931d01b1d5c2b2c2ebaef0326343'


def write(root):
    folder=root/trial.HOME
    locked=read(folder/'comparison.json',RESULT)
    source=read(folder/'alert-source.json',trial.SOURCE)
    detectors=iter(read(folder/'detector.json',locked['detector'])['rows'])
    motion=iter(read(folder/'temporal.json',locked['temporal'])['rows'])
    cases={}
    for name in trial.SCENES:
        event=source['events'][name]
        area={v:g['xyxy'] for g in event['areas'] for v in g['frames']}
        items=[]
        for row,record in zip(event['frames'][:-1],locked['scenes'][name]['rows'],strict=True):
            a,b=next(detectors),next(motion)
            require(a['key']==b['key']==row['digest']==fingerprint((folder/row['file']).read_bytes())
                    and record['frame']==row['frame'] and row['pose']=='prior','Incorrect frame')
            def pixels(box):
                return [t*s for t,s in zip(box,(640,360,640,360))] if box else None
            fused=b['decisions'].get('joint',{})
            items.append(dict(file=row['file'],clock=row['clock'],delta=record['delta'],edge=record['edge'],
                  truth=area.get(row['frame']),alarm=a['alarm'],base=pixels(a['base']),extra=pixels(a['extra']),
                  primary=pixels(a['primary_box']),secondary=pixels(a['secondary_box']),
                  scores=[a['primary'],a['secondary']],joint=pixels(fused.get('adjusted')) if fused.get('send') else None,
                  state=b['state'],number=row['frame']))
        cases[name]=dict(day=event['day'],camera=event['camera'],start=event['first_candidate'],
                         later=event['areas'][1]['frames'][0],prior=event['last_no_distinct_plume'],items=items)
    text=json.dumps(cases,ensure_ascii=False,allow_nan=False).replace('<',r'\u003c')
    print(trial.clips.maps.store(folder/'首烟时刻核对.html',PAGE.replace('/*DATA*/',text).encode()))


PAGE=r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>首烟时刻核对</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#101c26;color:white;font:14px/1.45 system-ui,sans-serif}
main{display:flex;flex-direction:column;gap:10px;padding:16px;height:100dvh;max-width:1450px;margin:auto}
header,section,nav,footer,.row{display:flex;flex-wrap:wrap;gap:9px;align-items:center}
section,header,footer{justify-content:space-between}h1{font-size:19px;margin:0}
button,select{background:#203543;border:1px solid #456070;border-radius:6px;font:inherit;color:white;padding:6px 10px;cursor:pointer}
button[aria-pressed=true],button:hover{background:#abecd8;color:#112a31}button:disabled{opacity:.4}
figure{margin:0;background:#080e13;flex:1;min-height:215px;position:relative;overflow:hidden}
figure svg{position:absolute;width:100%;height:100%}figure span{position:absolute;bottom:5px;left:8px;color:white;font-size:12px;background:#081525cc;padding:2px 6px;border-radius:3px}
#ref{stroke:#59f4bd;stroke-dasharray:5 3}#pred{stroke:#ffbf57}rect{fill:none;stroke-width:2px;vector-effect:non-scaling-stroke}
time{font-weight:600;font-variant-numeric:tabular-nums}small,footer{font-size:13px;color:#acc4d4}
input{accent-color:#84e2c6}#idx{flex:1;cursor:pointer}#status{color:#ffcd7e}#refkey{color:#6cf4c1}
@media(max-width:900px){main{padding:9px;gap:6px}select,button{padding:5px 7px}.row,header,section,footer,nav{gap:6px}}
</style><main>
<header><div class="row"><h1>首烟时刻核对</h1>
<select id="scene" aria-label="录像"><option value="coyote">Coyote Fire</option><option value="pickett">Pickett Fire</option></select></div>
<small id="source"></small></header>
<section><div class="row">
<select id="method" aria-label="定位方式"><option value="watch">告警和补查定位</option>
<option value="primary">主模型原始框</option><option value="secondary">辅助模型原始框</option>
<option value="joint">双模型加时序复核</option></select>
<label id="refkey"><input id="truth" type="checkbox" checked>目视候选</label>
<button id="zoom" aria-pressed="false">放大参考区</button></div><span id="status"></span></section>
<figure><svg id="photo" role="img" aria-label="原始机位画面" xmlns="http://www.w3.org/2000/svg">
<image id="im" width="640" height="360"/><rect id="ref"/><rect id="pred"/></svg>
<span>ALERTCalifornia | UC San Diego　·　PG&amp;E / CAL FIRE</span></figure>
<section><time id="clock"></time><b id="delta"></b><small id="state"></small></section>
<nav><button id="prev">上一张</button><input id="idx" type="range" min="0" value="0" aria-label="采集画面"><button id="next">下一张</button></nav>
<nav><button id="before">前次观测</button><button id="start">首个候选</button>
<button id="end">首分钟末张</button><button id="later">后续烟羽</button><small id="gap"></small></nav>
<footer>按机位叠字计时。绿色框为待核区域，橙色框为所选模型输出。原始框可能低于告警阈值。</footer>
</main><script>
const cases=/*DATA*/,q=id=>document.getElementById(id);
let scene,frames,pos=0,zoom=false;
function rect(id,b){
 const node=q(id);node.style.display=b?'':'none';
 if(b)Object.entries({x:b[0],y:b[1],width:b[2]-b[0],height:b[3]-b[1]}).forEach(([k,v])=>node.setAttribute(k,v))
}
function render(){
 const x=frames[pos],method=q('method').value;
 q('clock').textContent=x.clock;
 q('delta').textContent=(x.delta===0?'首次候选':(x.delta>0?'+':'')+x.delta.toFixed(2)+' 秒')+(x.edge?' · 临界时刻':'');
 q('state').textContent=x.alarm?'主告警':x.base?'常规补查':x.extra?'辅助框可供复核':'无告警或常规补查框';
 q('gap').textContent=pos?'距前图 '+(x.delta-frames[pos-1].delta).toFixed(2)+' 秒':'本段首张';
 q('idx').value=pos;q('prev').disabled=!pos;q('next').disabled=pos+1===frames.length;
 let box=method==='watch'?x.base||x.extra:method==='joint'?x.base||x.joint:x[method];
 let s=box?'有定位框':'未给出定位框';
 if(method==='primary'||method==='secondary')s='分值 '+(100*x.scores[method==='primary'?0:1]).toFixed(2)+'%';
 if(box&&x.truth){
  const [l,t,r,b]=x.truth,[u,v,w,h]=box;
  const a=Math.max(0,Math.min(r,w)-Math.max(l,u))*Math.max(0,Math.min(b,h)-Math.max(t,v));
  s+=' · 交并比 '+(a/((w-u)*(h-v)+(r-l)*(b-t)-a)).toFixed(3)
 }
 if(method==='joint'&&x.state!=='ok')s+=x.state==='history'?' · 前序不足':' · 对齐失败';
 q('status').textContent=s;
 let anchor=x.truth||frames.find(f=>f.number===(x.number<scene.later?scene.start:scene.later)).truth;
 const [l,t,r,b]=anchor;
 const k=Math.min(1,Math.max(.2,(r-l)/320,(b-t)/180));
 q('photo').setAttribute('viewBox',zoom?[Math.min(640*(1-k),Math.max(0,(l+r)/2-320*k)),
  Math.min(360*(1-k),Math.max(0,(t+b)/2-180*k)),640*k,360*k].join(' '):'0 0 640 360');
 rect('ref',q('truth').checked&&x.truth);rect('pred',box);
 if(q('im').getAttribute('href')!==x.file){
  q('photo').style.visibility='hidden';
  q('im').onload=()=>q('photo').style.visibility='';
  q('im').onerror=()=>q('status').textContent='未找到原图';
  q('im').setAttribute('href',x.file)
 }
 q('zoom').textContent=zoom?'恢复全图':'放大参考区';q('zoom').setAttribute('aria-pressed',String(zoom))
}
function locate(n){pos=Math.min(Math.max(n,0),frames.length-1);render()}
function go(n){locate(frames.findIndex(x=>x.number===n))}
function change(){scene=cases[q('scene').value];frames=scene.items;
 q('source').textContent=scene.day+' · '+scene.camera+' · '+frames.length+' 张';
 q('idx').max=frames.length-1;zoom=false;go(scene.start)}
q('scene').onchange=change;q('method').onchange=q('truth').onchange=render;
q('zoom').onclick=()=>{zoom=!zoom;render()};q('idx').oninput=e=>locate(Number(e.target.value));
q('prev').onclick=()=>locate(pos-1);q('next').onclick=()=>locate(pos+1);q('before').onclick=()=>go(scene.prior);
q('start').onclick=()=>go(scene.start);q('later').onclick=()=>go(scene.later);
q('end').onclick=()=>go(frames.filter(f=>f.delta<=60).at(-1).number);
change();
</script></html>"""


if __name__=='__main__':
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    write(cli.parse_args().root.resolve())
