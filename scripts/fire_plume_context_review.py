"""Compare fixed-camera development exposures locally. The overlay never feeds inference."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from scripts.fire_feature_maps import checked, store
from scripts.fire_refine_metrics import _located
from scripts.fire_plume_context_eval import _overlap
from scripts.fire_site_review import datasets, require, station, photo

EVALUATION = "0f12c6c6e3760e1130b99187c467c238198de3c0a9d4bb97c9fed61ba679cb68"


def cards(root, encoded, folder, *, keyed=False):
    result = json.loads(checked(folder / "evaluation.json", EVALUATION))
    require(result["development_only"] and result["acceptance"] is False)
    samples = result["coverage"]["cases"]
    wanted = {(r["group"], r["stamp"]): r for r in samples}
    require(len(samples) == len(wanted))
    path, rows = datasets(root, encoded)["timeline"]
    last, output, mapping = {}, [], {}
    for item in sorted(rows, key=lambda r: r["stamp"]):
        group, stamp = item["group"], item["stamp"]
        past = last.get(group)
        last[group] = item
        row = wanted.pop((group, stamp), None)
        if row is None:
            continue
        (truth,) = row["truth"]
        local = datetime.fromtimestamp(stamp, ZoneInfo("America/Los_Angeles"))
        gap = stamp - past["stamp"] if past is not None else 0
        pair = 0 < gap <= 150 and past["size"] == item["size"]
        choices = {k: row["chosen"][k] for k in ("photo", "context", "history")}
        choices["best"] = row["best"]
        output.append(
            dict(
                view=station(group),
                date=local.strftime("%Y-%m-%d %H:%M:%S"),
                lag=row["lag"],
                current=photo(root, folder, path, item),
                prior=photo(root, folder, path, past) if pair else None,
                gap=gap if pair else None,
                size=item["size"],
                truth=truth,
                choices=choices,
                geometry=row["geometry"],
                hits={k: _located(box, [truth]) for k, box in choices.items()},
                overlaps={
                    k: float(_overlap(box, truth)[0]) if box else None
                    for k, box in choices.items()
                },
                iou=row["iou"],
            )
        )
        mapping[group, stamp] = output[-1]
    stats = result["coverage"]["windows"]["inclusive"]
    require(
        not wanted
        and len(output) == stats["frames"]
        and Counter(v["geometry"] for v in output) == stats["geometry"]
    )
    return mapping if keyed else output


def render(data, *, paired=False):
    payload = json.dumps(data, allow_nan=False).replace("<", r"\u003c")
    page = PAGE.replace("@@PAIR@@", "true" if paired else "false")
    if paired:
        page = page.replace("首分钟烟羽定位对照", "烟羽位置修正前后")
    return page.replace("@@CASES@@", payload).encode()


PAGE = """<!doctype html><html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' file:">
<title>首分钟烟羽定位对照</title>
<style>
*{box-sizing:border-box}
body{margin:0;color:#142c35;background:#f0f4f4;font:15px/1.5 system-ui,'PingFang SC',sans-serif}
main{max-width:1340px;margin:auto;padding:20px 3%}h1{font-size:24px;margin:0}
header,.row,nav,.actions,.legend,.pager{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
header,.row,nav{justify-content:space-between}header,p{margin:0 0 12px}
small,.note,p{color:#486571;font-size:13px}
header small{font-weight:600;letter-spacing:1px}header span{background:#e1eae8;color:#256054;border-radius:5px;padding:5px 10px}
button,select{color:#244250;font:inherit;padding:7px 12px;border:1px solid #cbd8d8;background:white;border-radius:8px;cursor:pointer}
button:disabled{opacity:.44;cursor:default}button:not(:disabled):hover{border-color:#00796b}
button[aria-pressed=true],#next{background:#07584f;color:white;border-color:#07584f}
nav{margin:10px 0;gap:6px}nav button{flex:auto;font-size:14px}
nav strong{padding-left:8px;font-variant-numeric:tabular-nums}
article{background:white;border:1px solid #d8e1e1;border-radius:14px;padding:16px}
#site{font-weight:700;font-size:18px}#time,#index{font-variant-numeric:tabular-nums}
#time{color:#46636e;font-size:14px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:14px 0}
figure{margin:0;min-width:0}figcaption{font-weight:600;margin-bottom:6px}
.frame{position:relative;aspect-ratio:4/3;overflow:hidden;background:#142731;border-radius:6px}
.view,.frame img,.box{position:absolute} .view,.frame img{width:100%;height:100%;top:0;left:0}
.frame img{display:block;user-select:none}
.box{outline:2px solid #ffcb4d;box-shadow:0 0 0 3px #0b142899;pointer-events:none}
.label{outline:2px dashed #49fff3;box-shadow:0 0 0 2px #00172788}
.empty{position:absolute;inset:0;display:grid;place-items:center;color:#e4f4f1}
[hidden]{display:none!important}
.actions{gap:7px}.legend{font-size:14px;gap:12px}.legend label{cursor:pointer}
input{accent-color:#00796b;vertical-align:middle}
i{display:inline-block;width:16px;height:12px;margin-right:5px;vertical-align:-1px;border:2px solid #dc9311}
i.truth{border:2px dashed #04867e}
#finding{background:#e9f4f1;color:#134c45;padding:10px 13px;border-radius:8px;margin:12px 0 0}
#finding b{margin-right:10px}
footer{margin-top:10px}.pager{gap:8px}#index{text-align:center;min-width:53px}
@media(max-width:760px){main{padding:12px}article{padding:11px}header span{display:none}
h1{font-size:21px}#site{font-size:16px}nav button{font-size:13px;padding:6px 8px}
.pair{grid-template-columns:1fr}body:not(.paired) .pair figure:first-child{order:2}
button,select{padding:7px 9px;font-size:14px}.row{gap:7px}.legend{gap:6px}.pager{width:100%;justify-content:space-between}
#finding{font-size:14px}.actions{width:100%}}
</style></head>
<body><main><header><div><small>森林防火　/　历史影像复核</small><h1>首分钟烟羽定位对照</h1></div>
<span>开发档案 · 仅供离线复核</span></header>
<nav id="filters" aria-label="按候选位置筛选"></nav>
<article><div class="row"><div><div id="site"></div><div id="time"></div></div>
<div class="pager"><button id="prev">← 上一张</button><span id="index" aria-live="polite"></span><button id="next">下一张 →</button></div></div>
<div id="finding" role="status"></div>
<div class="pair">
<figure><figcaption id="before"></figcaption><div class="frame" id="old"></div></figure>
<figure><figcaption id="after"></figcaption><div class="frame" id="now"></div></figure>
</div>
<div class="row"><div class="actions"><select id="model" aria-label="对照方案">
<option value="photo">当前候选排序</option><option value="context">加同机位历史</option>
<option value="history">原时序方案</option><option value="best">事后最佳重叠</option>
</select><button id="zoom" aria-pressed="true">放大标注区</button><button id="full" aria-pressed="false">全景</button></div>
<div class="legend"><label><input type="checkbox" id="truth" checked><i class="truth"></i>档案标注</label>
<label><input type="checkbox" id="show" checked><i></i><span id="legend">选中位置</span></label></div></div>
</article><footer class="note">以各机位中最早的档案起点计时，时间为拍摄地当地时间。标注只用于事后核对。交并比达到 0.5 才算定位命中。每张照片独立显示，事件按起数统计。</footer>
</main><script>
const paired=@@PAIR@@, rows=@@CASES@@, $=s=>document.getElementById(s);
const names={all:'全部',matched:'有合格框',centered:'中心命中但范围偏差',partial:'局部相交',disjoint:'完全偏离',missing:'缺少时序输入'};
const why={matched:'已有候选框符合标注',centered:'候选中心落在标注内，范围偏差较大',partial:'部分重叠，候选中心偏离标注',disjoint:'所有候选位置都在标注外',missing:'时序输入不可用，未生成候选框'};
let active='all', subset=rows, pos=0, zoom=true;
function filter(k){
 active=k; subset=rows.filter(r=>k==='all'||r.geometry===k); pos=0;
 for(const b of $('filters').children)b.setAttribute('aria-pressed',b.value===active);
 draw();
}
for(const [k,name] of Object.entries(names)){
 const n=rows.filter(r=>k==='all'||r.geometry===k).length;
 if(n){const b=document.createElement('button');b.textContent=name;b.value=k;
 const count=document.createElement('strong');count.textContent=n;b.append(count);
 b.onclick=()=>filter(k);$('filters').append(b)}
}
const pct=x=>100*x+'%';
function frame(id,path,r,selected){
 const box=$(id), ref=r.truth;
 box.replaceChildren();box.style.aspectRatio=r.size.join('/');
 const empty=document.createElement('div');empty.className='empty';box.append(empty);
 if(!path){empty.textContent='没有相邻的可比画面';return}
 const [x,y,u,v]=ref, factor=zoom?Math.min(10,.53/Math.max(u-x,v-y)):1;
 const bound=z=>Math.min(Math.max(0,z*factor-.5),factor-1);
 const view=document.createElement('div');view.className='view';
 Object.assign(view.style,{width:pct(factor),height:pct(factor),left:pct(-bound((x+u)/2)),top:pct(-bound((y+v)/2))});
 if(id==='now'&&selected&&zoom&&(selected[2]*factor<=bound((x+u)/2)||selected[3]*factor<=bound((y+v)/2)||
 selected[0]*factor>=1+bound((x+u)/2)||selected[1]*factor>=1+bound((y+v)/2))){
 $('after').textContent+=' · 切换全景查看'
 }
 const img=document.createElement('img');img.alt=id==='old'?'前一张画面':'当前画面';
 img.onerror=()=>{view.hidden=true;empty.textContent='原图不可用，请检查档案路径'};
 img.src=path;view.append(img);box.append(view);
 if(id==='old'&&!paired)return;
 function add(rect,cls){
  const [l,t,r,b]=rect, el=document.createElement('div');el.className='box '+cls;
  Object.assign(el.style,{left:pct(l),top:pct(t),width:pct(r-l),height:pct(b-t)});view.append(el)
 }
 if(selected&&$('show').checked)add(selected,'');
 if($('truth').checked)add(ref,'label')
}
function draw(){
 const r=subset[pos],k=$('model').value,chosen=r.choices[k],best=k==='best';
 $('prev').disabled=pos===0;$('next').disabled=pos===subset.length-1;$('index').textContent=(pos+1)+' / '+subset.length;
 $('site').textContent=r.view;$('time').textContent=r.date+'　档案起点 +'+r.lag+' 秒';
 $('zoom').setAttribute('aria-pressed',zoom);$('full').setAttribute('aria-pressed',!zoom);
 $('legend').textContent=best?'事后最佳框':'选中位置';
 const state=best?'事后对照 · 不计入检出':!chosen?'没有提示':r.hits[k]?'定位命中':'位置未命中';
 $('after').textContent='当前画面 · '+state;
 $('before').textContent=r.gap?r.gap+' 秒前 · 同一视野':'前一张画面';
 const lead=document.createElement('b');lead.textContent=why[r.geometry];
 const score=r.geometry==='missing'?'':'候选最高交并比 '+r.iou.toFixed(3)+(!best&&chosen?'　选中框 '+r.overlaps[k].toFixed(3):'');
 $('finding').replaceChildren(lead,score);
 if(paired){
  $('legend').textContent='事后核对框';
  $('before').textContent='修正前 · 交并比 '+r.overlap_before.toFixed(3);
  $('after').textContent='修正后 · 交并比 '+r.overlap_after.toFixed(3);
  lead.textContent='排在第 '+r.rank+' 位，未显示';
  $('finding').replaceChildren(lead,'同一张图，事后按标注找到。两种排序均未提示。');
  frame('old',r.current,r,r.original);frame('now',r.current,r,r.corrected);
 }else{
  frame('old',r.prior,r,null);frame('now',r.current,r,chosen)
 }
}
$('prev').onclick=()=>{if(pos){pos--;draw()}};
$('next').onclick=()=>{if(pos<subset.length-1){pos++;draw()}};
$('zoom').onclick=()=>{zoom=true;draw()};$('full').onclick=()=>{zoom=false;draw()};
for(const id of ['model','truth','show'])$(id).onchange=draw;
document.onkeydown=e=>{if(['SELECT','INPUT'].includes(e.target.tagName)||e.altKey||e.metaKey||e.ctrlKey)return;
 if(e.key==='ArrowLeft')$('prev').click();if(e.key==='ArrowRight')$('next').click()};
if(paired){
 document.body.classList.add('paired');$('filters').hidden=true;$('model').hidden=true;
}
filter('all')
</script></body></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "encoded", "folder"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    print(store(args.folder / "首分钟定位对照.html", render(cards(**vars(args)))))
