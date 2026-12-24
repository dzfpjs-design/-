import React,{useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {delayLabel,delayRange,dutyDisplay,micros,onsetDelay,reviewedOnset} from './fire-onset-delay.mjs';
import './industry-fire-onset.css';

const labels={clear:'未见烟',smoke:'可见烟',uncertain:'看不清',other:'仅别处有烟'};
const sceneKinds={cloud:'云雾',landmark:'固定地物',plume:'其他烟羽'};
const validBox=box=>Array.isArray(box)&&box.length===4&&box.every(x=>Number.isFinite(x)&&x>=0&&x<=1)
  &&box[0]<box[2]&&box[1]<box[3];
const equalBox=(a,b)=>a==null?b==null:validBox(b)&&a.every((x,i)=>x===b[i]);
function validContext(frame){
  const group=frame.context;
  if(group===undefined)return !frame.context_needs_review&&!frame.context_conflict;
  return Array.isArray(group)&&group.length>0&&group.length<=4&&
    group.every(s=>typeof s?.kind==='string'&&Object.hasOwn(sceneKinds,s.kind)&&validBox(s.region))&&
    [frame.context_needs_review,frame.context_conflict].every(f=>f===undefined||typeof f==='boolean')&&
    (!frame.context_conflict||frame.context_needs_review);
}
function overlaps(a,b){
  if(!a||!b)return false;
  const area=r=>(r[2]-r[0])*(r[3]-r[1]);
  const common=[0,1].reduce((v,i)=>v*Math.max(0,Math.min(a[i+2],b[i+2])-Math.max(a[i],b[i])),1);
  return 3*common>=(area(a)+area(b))*(1-1e-12);
}
const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hourCycle:'h23',
  hour:'2-digit',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3});
const day=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
const valid=at=>micros(at)!==null;
const date=at=>day.format(new Date(at));
function Time({at,alarm}){
  if(!at)return <>暂无记录</>;
  return <time dateTime={at} title={date(at)+' '+clock.format(new Date(at))}>
    {date(at)!==date(alarm)&&date(at).slice(5)+' '}{clock.format(new Date(at))}
  </time>;
}

function checked(data,at){
  if(!Number.isSafeInteger(data?.version)||!Array.isArray(data.frames)||!valid(data.alarm_at)
    ||(at&&Date.parse(at)!==Date.parse(data.alarm_at))||!valid(data.smoke_at)
    ||[data.clear_at,data.posted_at,data.shown_at,data.assigned_shown_at,data.admin_shown_at].some(t=>t!=null&&!valid(t))
    ||(data.alarm_region!=null&&!validBox(data.alarm_region))
    ||data.frames.some(f=>!Number.isSafeInteger(f.index)||f.index<0||!valid(f.at)||!validContext(f)
      ||(f.region!=null&&(!validBox(f.region)||!['smoke','other'].includes(f.needs_review?f.previous_label:f.label)))
      ||(f.needs_review&&(f.label!==null||!['smoke','other'].includes(f.previous_label)))
      ||((f.label==='other'||f.previous_label==='other')&&!f.region)
      ||micros(f.at)>=micros(data.alarm_at)||!(f.label===null||Object.hasOwn(labels,f.label)))
    ||new Set(data.frames.map(f=>f.index)).size!==data.frames.length)throw Error();
  return {...data,frames:[...data.frames].sort((a,b)=>micros(a.at)-micros(b.at)||a.index-b.index)};
}

// A stalled response must not trap the reviewer behind disabled controls.
async function bounded(parent,run){
  const child=new AbortController();
  const cancel=()=>child.abort();
  parent.signal.addEventListener('abort',cancel,{once:true});
  let timer;
  try{
    const limit=new Promise((_,reject)=>{
      timer=window.setTimeout(()=>{cancel();reject(Error());},15000);
    });
    return await Promise.race([limit,run(child.signal)]);
  }finally{
    window.clearTimeout(timer);
    parent.signal.removeEventListener('abort',cancel);
  }
}

// The current request, object URL and the rendered image must all agree.
function usePhoto(path,requestFile){
  const [state,set]=useState(null);
  const [attempt,retry]=useState(0);
  useEffect(()=>{
    if(!path){set(null);return;}
    const ctrl=new AbortController();
    let src;
    set(null);
    (async()=>{
      try{
        const blob=await bounded(ctrl,async signal=>{
          const response=await requestFile(path,{signal,cache:'no-store'});
          if(!response.ok)throw Object.assign(Error(),{status:response.status});
          return response.blob();
        });
        if(ctrl.signal.aborted)return;
        if(!blob.size||!['image/jpeg','image/png'].includes(blob.type.split(';')[0]))throw Error();
        src=URL.createObjectURL(blob);
        set({path,attempt,src});
      }catch(error){
        if(!ctrl.signal.aborted)set({path,attempt,failed:true,denied:[401,403,404,409,410].includes(error?.status)});
      }
    })();
    return ()=>{ctrl.abort();if(src)URL.revokeObjectURL(src);};
  },[path,requestFile,attempt]);
  if(!path||state?.path!==path||state.attempt!==attempt)return {};
  function loaded(img,failed=false){
    if(img.src!==state.src)return;
    const w=img.naturalWidth,h=img.naturalHeight;
    set(old=>old?.src===state.src?{...old,ratio:!failed&&w&&h?w/h:null,failed:failed||!w||!h}:old);
  }
  return {...state,loaded,retry:()=>retry(n=>n+1)};
}

function viewport(k,x=.5,y=.5){
  const clamp=v=>Math.min(1-.5/k,Math.max(.5/k,v));
  return {k,x:clamp(x),y:clamp(y)};
}

function Photo({title,photo,at,alarm,view,move,ready,region,draw,other,guide,jump,scene=[],active}){
  const drag=useRef(null);
  const [outline,preview]=useState(null);
  const {k,x,y}=view;
  function coords(e,rect){
    const axis=(v,center)=>+Math.max(0,Math.min(1,center+(Math.max(0,Math.min(1,v))-.5)/k)).toFixed(6);
    return [axis((e.clientX-rect.left)/rect.width,x),axis((e.clientY-rect.top)/rect.height,y)];
  }
  function selection(e,d){
    const [a,b]=d.from,[u,v]=coords(e,d.rect);
    if(Math.abs(a-u)*d.rect.width*k<3||Math.abs(b-v)*d.rect.height*k<3)return null;
    return [Math.min(a,u),Math.min(b,v),Math.max(a,u),Math.max(b,v)];
  }
  function finish(e,cancel=false){
    const d=drag.current;
    if(!d||d.id!==e.pointerId)return;
    drag.current=null;preview(null);
    if(!d.from||cancel||!ready||!draw||d.view!==view||d.src!==photo.src)return;
    const box=selection(e,d);
    if(box)draw(box);
  }
  function start(e){
    if(!ready||e.button!==0||!e.isPrimary)return;
    const el=e.currentTarget;
    const rect=el.getBoundingClientRect();
    if(draw){
      el.setPointerCapture(e.pointerId);
      drag.current={id:e.pointerId,from:coords(e,rect),rect,view,src:photo.src};
      return;
    }
    if(k===1){
      move(viewport(2,(e.clientX-rect.left)/rect.width,(e.clientY-rect.top)/rect.height));
      return;
    }
    el.setPointerCapture(e.pointerId);
    drag.current={id:e.pointerId,x,y,startX:e.clientX,startY:e.clientY,rect};
  }
  function pan(e){
    const d=drag.current;
    if(ready&&d?.id===e.pointerId){
      if(d.from){if(draw&&d.view===view)preview(selection(e,d));return;}
      move(viewport(k,d.x+(d.startX-e.clientX)/(d.rect.width*k),d.y+(d.startY-e.clientY)/(d.rect.height*k)));
    }
  }
  function key(e){
    const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
    if(!delta||!ready||k===1)return;
    e.preventDefault();
    move(viewport(k,x+delta[0]/(5*k),y+delta[1]/(5*k)));
  }
  const box=outline||region;
  const styleFor=b=>({left:(.5+k*(b[0]-x))*100+'%',top:(.5+k*(b[1]-y))*100+'%',
    width:k*(b[2]-b[0])*100+'%',height:k*(b[3]-b[1])*100+'%'});
  return <figure>
    <figcaption><b>{title}</b>{jump}<Time at={at} alarm={alarm}/></figcaption>
    <div className="ifo-viewer">
      {photo.failed?<button type="button" onClick={photo.retry}>重试加载{title}</button>:
        <>{!photo.ratio&&<span role="status">正在加载画面…</span>}
          {photo.src&&<div className="ifo-port" key={photo.src} tabIndex={ready&&k>1?0:-1}
            style={{'--ratio':photo.ratio||1,visibility:photo.ratio?'visible':'hidden'}}
            data-zoomed={k>1} data-drawing={!!draw} onPointerDown={start} onPointerMove={pan}
            onPointerUp={e=>finish(e)} onPointerCancel={e=>finish(e,true)}
            onLostPointerCapture={e=>finish(e,true)} onKeyDown={key}>
            <img alt={title} src={photo.src} draggable={false}
              onLoad={e=>photo.loaded(e.currentTarget)} onError={e=>photo.loaded(e.currentTarget,true)}
              style={{transform:'translate('+((.5-k*x)*100)+'%,'+((.5-k*y)*100)+'%) scale('+k+')'}}/>
            {scene.map((item,i)=><span key={i} className="ifo-scene" role="img"
              aria-label={'位置 '+(i+1)+' · '+sceneKinds[item.kind]} data-active={active===i}
              style={styleFor(item.region)}><b>{i+1}</b></span>)}
            {box&&<span className="ifo-box" role="img" aria-label={guide||title+'烟羽位置'} data-other={!!other}
              style={styleFor(box)}/>}
          </div>}
        </>}
    </div>
  </figure>;
}

export function JumpReference({frames,selected,select,disabled}){
  if(frames.length<2)return null;
  const oldest=frames[0]===selected;
  const target=oldest?frames.at(-1):frames[0];
  return <button type="button" className="ifo-jump" disabled={disabled}
    onClick={()=>select(target.index)}>{oldest?'看最近一张':'看最早一张'}</button>;
}

function Timeline({frames,selected,select,alarm,disabled,describe}){
  const rail=useRef(null);
  const pos=frames.indexOf(selected);
  useEffect(()=>{
    const el=rail.current,active=el.querySelector('[aria-pressed=true]');
    if(!active)return;
    const center=()=>{el.scrollLeft=active.offsetLeft-(el.clientWidth-active.offsetWidth)/2;};
    center();
    const observer=new ResizeObserver(center);
    observer.observe(el);
    return ()=>observer.disconnect();
  },[selected.index]);
  return <div className="ifo-timeline">
    <button type="button" aria-label="上一张报警前画面" disabled={disabled||!pos}
      onClick={()=>select(frames[pos-1].index)}>‹</button>
    <div className="ifo-rail" role="group" aria-label="报警前画面" ref={rail}>
      {frames.map(f=><button type="button" key={f.index} data-index={f.index} data-label={f.label||'none'}
        disabled={disabled} aria-pressed={f===selected} onClick={()=>select(f.index)}>
        <Time at={f.at} alarm={alarm}/><span>{describe?describe(f):f.needs_review?'位置待核':labels[f.label]||'待判断'}{f.region&&' ▣'}
          {f.context_needs_review?' · 同图待核':f.context?' · '+f.context.length+' 处':''}</span>
      </button>)}
    </div>
    <button type="button" aria-label="下一张报警前画面" disabled={disabled||pos===frames.length-1}
      onClick={()=>select(frames[pos+1].index)}>›</button>
  </div>;
}

export {Photo,Timeline,usePhoto,viewport,bounded};

export function ComparisonMode({mode,change,disabled}){
  return <div className="ifo-compare" role="group" aria-label="画面对照">
    {Object.entries({pair:'双图',before:'报警前',alarm:'报警时'}).map(([key,label])=>
      <button type="button" key={key} aria-pressed={mode===key}
        disabled={disabled} onClick={()=>change(key)}>{label}</button>)}
  </div>;
}

function Summary({data}){
  const time=at=><Time at={at} alarm={data.alarm_at}/>;
  const duty=dutyDisplay(data),delay=onsetDelay(data),range=delayRange(data);
  const reviewed=reviewedOnset(data);
  const title=!reviewed?'首次见烟':reviewed.clear==null?'最早可见烟画面':'未见烟至可见烟';
  const admin=data.admin_shown_at??(data.display_role==='admin'?data.shown_at:null);
  return <dl className="ifo-summary">
    <div data-confirmed={!!reviewed}><dt>{title}</dt><dd>{reviewed?
      <>{reviewed.clear!=null&&<>{time(data.clear_at)} 至 </>}{time(data.smoke_at)}</>:
      data.frames.some(f=>f.needs_review)?'位置待核对':'尚未确认'}</dd></div>
    <div><dt>报警画面时间</dt><dd>{time(data.alarm_at)}</dd></div>
    <div><dt>{data.opening?'报警登记时间':'并入事件时间'}</dt><dd>{time(data.posted_at)}</dd></div>
    {delay&&range&&<div className="ifo-delay">
      <dt>见烟至值班页显示（按收图时间）</dt>
      <dd>{range.text}{range.warning&&<strong>{range.warning}</strong>}</dd>
      <dd>
        <span title={delay.untilPosted+' 秒'}>见烟画面收图至登记 {delayLabel(delay.untilPosted)}</span>
        <span title={delay.afterPosted+' 秒'}>登记至显示 {delayLabel(delay.afterPosted)}</span>
      </dd>
    </div>}
    {data.opening&&<div>
      <dt>值班页面首次显示</dt><dd>{time(duty)}</dd>
      {admin&&<><dt>管理页面首次显示</dt><dd>{time(admin)}</dd></>}
    </div>}
  </dl>;
}

function Review({frame,original,requestJSON,requestFile,locked,close}){
  const path=original+'/onset';
  const archived=!!frame.onset_history&&!frame.onset;
  const dialog=useRef(null),request=useRef(null);
  const [data,replace]=useState(null),[index,select]=useState(null);
  const [view,move]=useState(()=>viewport(1));
  const [comparison,compare]=useState('pair');
  const [saving,busy]=useState(false),[retry,remember]=useState(null);
  const [error,warn]=useState(''),[status,tell]=useState('');
  const [editing,edit]=useState(false),[draft,draw]=useState(null);
  const [place,pick]=useState(null);
  const [pendingScene,stage]=useState(null);
  const selected=data?.frames.find(f=>f.index===index);
  const scene=pendingScene||selected?.context||[];
  const sceneMode=editing==='scene';
  const focused=scene[place];
  const chosen=draft||focused?.region;
  const main=selected?.needs_review?null:selected?.region;
  const conflict=sceneMode&&chosen&&(overlaps(chosen,main)||scene.some((s,i)=>i!==place&&overlaps(s.region,chosen)));
  const left=usePhoto(selected&&!archived?path+'/'+index:null,requestFile);
  const right=usePhoto(selected&&!archived?original:null,requestFile);
  const mismatch=!!(left.ratio&&right.ratio&&Math.abs(left.ratio-right.ratio)>.001);
  const ready=!!(left.ratio&&right.ratio&&!mismatch);
  const visible=ready?comparison:'pair';
  const blocked=locked||saving||!ready||visible==='alarm';
  const target=selected?.region||data?.alarm_region;
  function editingMode(active){
    edit(active);draw(null);tell('');
    pick(null);stage(null);
    if(active==='scene')move(viewport(1));
  }
  function focusPlace(i){
    if(saving||retry||draft)return;
    tell('');pick(i);
    const region=scene[i]?.region;
    if(!region){move(viewport(1));return;}
    const [l,t,r,b]=region;
    move(viewport([4,2].find(k=>Math.max(r-l,b-t)*k<=.8)||1,(l+r)/2,(t+b)/2));
  }

  async function read(message=''){
    if(request.current)return;
    const ctrl=new AbortController();
    request.current=ctrl;
    replace(null);warn('');editingMode(false);remember(null);compare('pair');
    try{
      const result=checked(await bounded(ctrl,signal=>requestJSON(archived?path+'/history':path,{signal,cache:'no-store'})),frame.at);
      if(archived!==!!result.archived)throw Error();
      if(ctrl.signal.aborted)return;
      replace(result);
      select(previous=>result.frames.some(f=>f.index===previous)?previous:result.frames.at(-1)?.index);
      tell(message);
    }catch(e){
      if(!ctrl.signal.aborted)warn([401,403,404].includes(e?.status)?'当前无权查看或画面已不可用。':'暂时无法读取见烟时间。');
    }finally{
      if(request.current===ctrl)request.current=null;
    }
  }
  useEffect(()=>{
    const el=dialog.current;
    el.showModal();
    read();
    return ()=>{
      request.current?.abort();request.current=null;
      if(el.open)el.close();
    };
  },[]);

  async function save(body){
    if(request.current||blocked||body.index!==index)return;
    const ctrl=new AbortController();
    request.current=ctrl;
    busy(true);warn('');tell('');
    try{
      const reply=checked(await bounded(ctrl,signal=>requestJSON(path,{
        method:'POST',body:JSON.stringify(body),signal})),frame.at);
      if(ctrl.signal.aborted)return;
      const saved=reply.frames.find(f=>f.index===body.index);
      const matches=body.context?
        !saved?.context_needs_review&&body.context.length===(saved?.context||[]).length
        &&body.context.every((s,i)=>saved.context[i].kind===s.kind&&equalBox(s.region,saved.context[i].region))
        &&saved?.label===selected.label&&equalBox(selected.region,saved?.region):
        saved&&!saved.needs_review&&saved.label===body.label&&equalBox(body.region,saved.region);
      if(!saved||saved.at!==selected.at||reply.version<body.version||!matches||
        !equalBox(reply.alarm_region,data.alarm_region)){
        request.current=null;await read('记录已更新，请重新核对。');return;
      }
      replace(reply);remember(null);editingMode(false);
      tell(body.context?'同图标注已保存':body.label?'已保存 · '+labels[body.label]:'已撤销标记');
    }catch(e){
      if(ctrl.signal.aborted)return;
      if([401,403,404,409,422].includes(e?.status)){
        request.current=null;
        await read(e.status===409?'记录已更新，请重新核对。':'标记未保存，请重新核对。');
      }else{
        remember(body);warn('保存结果待确认。');
      }
    }finally{
      if(request.current===ctrl)request.current=null;
      if(!ctrl.signal.aborted)busy(false);
    }
  }
  const vote=(label,box=null)=>save({version:data.version,request_id:crypto.randomUUID(),index,label,
    ...(box?{region:box}:{})});
  function updateScene(kind){
    if(blocked||retry||!sceneMode||(!kind&&!focused))return;
    const next=scene.slice();
    if(kind){
      if(!chosen||conflict||(!focused&&scene.length>=4))return;
      next[place??next.length]={kind,region:chosen};
    }else next.splice(place,1);
    if(selected.context_needs_review){
      stage(next);pick(null);draw(null);move(viewport(1));tell('');
      return;
    }
    save({version:data.version,request_id:crypto.randomUUID(),index,context:next});
  }
  const choose=next=>{
    if(comparison==='alarm')compare('before');
    select(next);tell('');
  };
  const caption=archived?'见烟复核记录':'核对见烟时间';
  const preventExit=saving||!!retry||!!draft||!!pendingScene;
  return createPortal(<dialog ref={dialog} className="ifo-dialog" data-loaded={!!selected&&!archived} aria-label={caption}
    onCancel={e=>{e.stopPropagation();if(preventExit)e.preventDefault();}}
    onClose={e=>{if(!e.currentTarget.open)close();}}>
    <header>
      <div><h2>{caption}</h2><span>{frame.subject} · {data&&date(data.alarm_at)} 收图时间（北京）</span></div>
      <button type="button" aria-label="关闭" disabled={preventExit} onClick={()=>dialog.current.close()}>关闭</button>
    </header>
    {!data?<div className="ifo-state">{error?<><span role="alert">{error}</span>
      <button type="button" onClick={()=>read()}>重试</button></>:<span role="status">正在读取画面…</span>}</div>:
      !selected?<div className="ifo-state">暂无报警前画面</div>:archived?<section className="ifo-history">
        <Summary data={data}/>
        <h3>报警前复核 · 原图已到期</h3>
        <ol>{data.frames.map(f=><li key={f.index}>
          <Time at={f.at} alarm={data.alarm_at}/>
          <span data-label={f.label}>{f.needs_review?'原判'+labels[f.previous_label]+' · 报警位置已变':
            labels[f.label]||'未判断'}</span>
          {f.region&&<span>已标位置</span>}
          {f.context&&<span>{f.context_needs_review?'同图标注待核':'同图标注'} · {f.context.map(s=>sceneKinds[s.kind]).join('、')}</span>}
        </li>)}</ol>
      </section>:<>
        <Summary data={data}/>
        <div className="ifo-tools">
          <b aria-live="polite">{sceneMode?(conflict?'位置重叠，请调整':draft?'选择位置类型':focused?'拖框可调整位置':
            scene.length===4?'选择已有位置':'拖框标出另一处'):editing?'拖框标出烟羽':selected.needs_review?'报警位置已变，请重新核对':
            '相差 '+delayLabel((micros(data.alarm_at)-micros(selected.at))/1000000)}　{data.frames.indexOf(selected)+1}/{data.frames.length}</b>
          <ComparisonMode mode={visible} change={compare} disabled={!ready||saving||!!retry||editing}/>
          <div role="group" aria-label="两图同步缩放">
            {target&&<button type="button" disabled={!ready} onClick={()=>move(viewport(4,
              (target[0]+target[2])/2,(target[1]+target[3])/2))}>定位烟羽</button>}
            {[1,2,4,8].map(k=><button type="button" key={k} disabled={!ready}
              aria-pressed={view.k===k} onClick={()=>move(viewport(k,view.x,view.y))}>
              {k===1?'全图':k+'×'}
            </button>)}
          </div>
        </div>
        <div className="ifo-pair" data-mode={visible}>
          <Photo key={index} title="报警前画面" photo={left} at={selected.at} alarm={data.alarm_at}
            jump={<JumpReference frames={data.frames} selected={selected} select={choose} disabled={editing||saving||!!retry}/>}
            region={draft||selected.region} other={!draft&&(selected.label==='other'||selected.needs_review)}
            scene={scene} active={sceneMode?place:null} guide={draft&&sceneMode?'同图选区':undefined}
            draw={editing&&!blocked&&!retry&&(!sceneMode||focused||scene.length<4)?draw:null}
            {...{view,move,ready}}/>
          <Photo title="报警原图" photo={right} at={data.alarm_at} alarm={data.alarm_at}
            region={data.alarm_region} {...{view,move,ready}}/>
        </div>
        {sceneMode?<div className="ifo-places" role="group" aria-label="同图位置">
          {scene.map((s,i)=><button type="button" key={i} disabled={saving||!!retry||!!draft}
            aria-pressed={place===i} onClick={()=>focusPlace(i)}>{i+1} · {sceneKinds[s.kind]}</button>)}
          {scene.length<4&&<button type="button" aria-pressed={place===null} disabled={saving||!!retry||!!draft}
            onClick={()=>focusPlace(null)}>＋ 新位置</button>}
          {selected.context_needs_review&&!draft&&(scene.some(s=>overlaps(s.region,main))?
            <span role="alert">请先调整重叠位置</span>:
            <button type="button" disabled={blocked||!!retry} onClick={()=>save({
              version:data.version,request_id:crypto.randomUUID(),index,context:scene})}>
              {scene.length?'确认保存 '+scene.length+' 处':'确认清空同图标注'}</button>)}
        </div>:<Timeline frames={data.frames} selected={selected} select={choose} alarm={data.alarm_at}
          disabled={editing||saving||!!retry}/>}
        <footer>
          {sceneMode?<div className="ifo-votes" role="group" aria-label="同图位置标注">
            {Object.entries(sceneKinds).map(([key,label])=><button type="button" key={key}
              disabled={blocked||!!retry||!chosen||!!conflict||(!draft&&focused?.kind===key)}
              aria-pressed={!draft&&focused?.kind===key} onClick={()=>updateScene(key)}>{label}</button>)}
            {focused&&!draft&&<button type="button" disabled={blocked||!!retry} onClick={()=>updateScene(null)}>移除位置</button>}
            <button type="button" disabled={saving||!!retry} onClick={()=>editingMode(false)}>
              {pendingScene?'放弃修改':draft?'取消':'返回'}</button>
          </div>:editing?<div className="ifo-votes" role="group" aria-label="烟羽位置判定">
            <button type="button" disabled={blocked||!!retry||!draft}
              data-label="smoke" onClick={()=>vote('smoke',draft)}>这处可见烟</button>
            <button type="button" disabled={blocked||!!retry||!draft}
              data-label="other" onClick={()=>vote('other',draft)}>仅别处有烟</button>
            {selected.region&&selected.label==='smoke'&&!draft&&<button type="button" disabled={blocked||!!retry}
              onClick={()=>vote('smoke')}>仅移除框</button>}
            <button type="button" disabled={saving||!!retry} onClick={()=>editingMode(false)}>取消</button>
          </div>:<div className="ifo-votes" role="group" aria-label="报警前画面判断">
            {['clear','smoke','uncertain'].map(key=><button key={key} type="button" data-label={key}
              aria-pressed={selected.label===key} disabled={blocked||!!retry||selected.label===key}
              onClick={()=>vote(key,key==='smoke'?selected.region:null)}>{labels[key]}</button>)}
            <button type="button" disabled={blocked||!!retry} onClick={()=>editingMode(true)}>
              {selected.region?'修改位置':'标记烟羽'}</button>
            <button type="button" disabled={blocked||!!retry} onClick={()=>editingMode('scene')}>
              {selected.context_needs_review?'同图待核':scene.length?'同图标注 '+scene.length:'同图标注'}</button>
            <button type="button" disabled={blocked||!!retry||(!selected.label&&!selected.needs_review)} onClick={()=>vote(null)}>撤销标记</button>
          </div>}
          {mismatch?<span role="alert">两张画面比例不一致，无法标记。</span>:
            retry&&!saving?<div className="ifo-retry"><span role="alert">{error}</span>
              <button type="button" disabled={blocked} onClick={()=>save(retry)}>重试保存</button>
              <button type="button" onClick={()=>read()}>刷新</button></div>:
            <span role="status">{saving?'正在保存…':status}</span>}
        </footer>
      </>}
  </dialog>,document.body);
}

export default function FireOnset({frame,url,requestJSON,requestFile,locked}){
  const [show,setShow]=useState(false);
  const original=url+'/'+frame.id;
  return <>
    <button className="ifo-open" type="button" aria-haspopup="dialog" disabled={locked}
      onClick={()=>setShow(true)}>{frame.onset_history&&!frame.onset?'见烟复核记录':'核对见烟时间'}</button>
    {show&&<Review key={original} {...{frame,original,requestJSON,requestFile,locked}} close={()=>setShow(false)}/>}
  </>;
}
