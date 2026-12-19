import React,{useState,useEffect,useRef} from 'react';
import './industry-scene.css';

const when=v=>new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const format=s=>s.replace(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)/g,when);
const state=t=>t.escalated?'签收超时':({queued:'等待自动办理',needs_input:'待补资料',paused:'已暂停',failed:'待重试'})[t.automation]||
  ({in_progress:'办理中',pending:'待签收',completed:'已归档'})[t.status];
const numeric=x=>Number(x).toFixed(5);
function useRemote(load,path,version,background){
  const [reply,show]=useState(null);
  useEffect(()=>{
    if(!path)return;
    const control=new AbortController();
    load(path,{signal:control.signal,cache:'no-store'}).then(data=>{
      if(!control.signal.aborted)show({path,version,data});
    }).catch(e=>{if(!control.signal.aborted)show({path,version,error:e.message||'未能读取记录'});});
    return ()=>control.abort();
  },[load,path,version,background]);
  return reply?.path===path&&reply.version===version?reply:{};
}
function Assistant({item,path,requestJSON,refresh,go}){
  const [version,reload]=useState(0);
  const url=path+'/tasks/'+item.id+'/conversation';
  const {data,error}=useRemote(requestJSON,url,version);
  const [thread,choose]=useState(null),[history,view]=useState(false),[input,type]=useState('');
  const [result,set]=useState(null),[busy,lock]=useState(false),[fault,warn]=useState('');
  const pending=useRef(null),body=useRef(null);
  const turns=result||data||[],current=thread||turns[0]?.thread;
  const sessions=turns.filter((v,i)=>turns.findIndex(t=>t.thread===v.thread)===i);
  const messages=turns.filter(m=>m.thread===current).reverse();
  useEffect(()=>{if(!history&&body.current)body.current.scrollTop=body.current.scrollHeight;},[history,messages.length]);
  async function ask(question){
    if(busy||!question.trim())return;
    lock(true);warn('');
    const sent=pending.current||{version:item.version,thread:current||crypto.randomUUID(),
      request_id:crypto.randomUUID(),question:question.trim()};
    pending.current=sent;
    try{
      const response=await requestJSON(url,{method:'POST',body:JSON.stringify(sent)});
      pending.current=null;choose(sent.thread);set(response);type('');view(false);
    }catch(e){
      if([400,401,403,404,409,422].includes(e.status)){
        pending.current=null;if(e.status===409)refresh();
      }
      warn(e.message||'发送未确认，请重试。');
    }finally{lock(false);}
  }
  return <div className="fx-chat">
    <header><b>业务助手</b>
      <button disabled={busy||!!pending.current} onClick={()=>view(!history)}>{history?'返回对话':'历史对话'}</button>
      <button disabled={busy||!!pending.current} onClick={()=>{choose(crypto.randomUUID());view(false);type('');}}>新对话</button>
    </header>
    <div className="fx-context"><strong>{item.title}</strong><small>{item.current_step_name} · {state(item)}</small></div>
    <div className="fx-messages" ref={body}>
      {error?<div role="alert">{error} <button onClick={()=>reload(n=>n+1)}>重新读取</button></div>:
       !data?<small>读取对话中…</small>:history?<>
         {!sessions.length&&<p>本事件还没有对话。</p>}
         {sessions.map(m=><button key={m.thread} onClick={()=>{choose(m.thread);view(false);}}>{m.question}<small>{when(m.at)}</small></button>)}
       </>:<>
         {!messages.length&&<p>可以问我这件事由谁办理、还缺什么资料，或者核对最近的处理记录。</p>}
         {messages.map(m=><article key={m.id}>
           <p className="fx-question">{m.question}</p>
           <small>{when(m.at)}{m.answer.version!==item.version?' · 当时进度':''}</small>
           <strong>{m.answer.state}</strong>
           {m.answer.lines.map((s,i)=><p key={i}>{format(s)}</p>)}
         </article>)}
       </>}
      {busy&&<small role="status">正在核对办理记录…</small>}
      {fault&&<div role="alert">{fault} {pending.current&&<button disabled={busy} onClick={()=>ask(pending.current.question)}>核对并重试</button>}</div>}
    </div>
    {!history&&<div className="fx-compose">
      <div>{['下一步怎么做','办理依据','处理进度'].map(s=><button disabled={!data||busy||!!pending.current} key={s} onClick={()=>ask(s)}>{s}</button>)}</div>
      <form onSubmit={e=>{e.preventDefault();ask(input);}}>
        <input aria-label="询问业务助手" value={input} maxLength={500} disabled={!data||busy||!!pending.current}
          placeholder="询问当前事件" onChange={e=>type(e.target.value)}/>
        <button disabled={!input.trim()||busy||!data||!!pending.current} className="ia-primary">发送</button>
      </form>
    </div>}
    <button onClick={go} className="fx-open" disabled={busy}>打开办理记录　→</button>
  </div>;
}

function Position({item,save,cancel,locating,choose}){
  const [reason,why]=useState(''),[busy,lock]=useState(false),[error,warn]=useState('');
  const request=useRef(null);
  async function submit(e){
    e.preventDefault();
    const value={longitude:Number(locating.lon),latitude:Number(locating.lat),reason:reason.trim(),
      version:item.version,revision:item.point?.revision||0};
    if(!request.current||request.current.key!==JSON.stringify(value))
      request.current={key:JSON.stringify(value),id:crypto.randomUUID()};
    lock(true);warn('');
    try{await save({...value,request_id:request.current.id});}
    catch(e){warn(e.message||'没有保存成功，请重试。');}finally{lock(false);}
  }
  return <form className="fx-position" onSubmit={submit}><fieldset disabled={busy}>
    <b>核对位置 · WGS84</b>
    <div>{[['lon','经度',180],['lat','纬度',90]].map(([key,name,n])=>
      <label key={key}>{name}<input required type="number" step="any" min={-n} max={n}
        value={locating[key]} onChange={e=>choose({...locating,[key]:e.target.value})}/></label>)}</div>
    <input required aria-label="位置依据" placeholder="位置依据，如现场测量" maxLength={180} value={reason} onChange={e=>why(e.target.value)}/>
    {error&&<p role="alert">{error}</p>}
    <div><button type="button" onClick={cancel}>取消</button><button disabled={!reason.trim()} className="ia-primary">{busy?'保存中…':'确认位置'}</button></div>
  </fieldset></form>;
}

const merc=([x,y])=>[Number(x)*20037508.3427892/180,Math.log(Math.tan((90+Math.max(-85.051129,Math.min(85.051129,Number(y))))*Math.PI/360))*6378137];
const plain=([x,y])=>[Number(x),Number(y)];
const outline=t=>t.point?[[t.point.lon,t.point.lat]]:t.boundary;
function SceneMap({items,item,select,maps,path,requestFile,locating,choose}){
  const viewport=useRef(null);
  const [[width,height],resize]=useState([750,486]);
  const midX=width/2,midY=height/2;
  useEffect(()=>{
    if(typeof ResizeObserver==='undefined')return;
    const observer=new ResizeObserver(([{contentRect:box}])=>{
      if(box.width&&box.height)resize([Math.max(260,Math.round(box.width)),Math.max(200,Math.round(box.height))]);
    });
    observer.observe(viewport.current);
    return ()=>observer.disconnect();
  },[]);
  const [layer,pick]=useState(''),[img,setImg]=useState(null),[fail,warn]=useState(false),[attempt,reload]=useState(0);
  const [zoom,scale]=useState(1),[pan,move]=useState([0,0]),drag=useRef(null);
  const map=maps.find(m=>m.id===layer),project=map?.crs==='EPSG:3857'?merc:plain;
  const points=items.flatMap(t=>[...outline(t),...t.boundary]).map(project);
  const box=map?.bounds;
  const ready=!!(points.length||box);
  useEffect(()=>{
    setImg(null);warn(false);
    if(!layer)return;
    const ctl=new AbortController();let blob;
    requestFile(path+'/situation/maps/'+layer,{signal:ctl.signal,cache:'no-store'}).then(x=>x.blob()).then(src=>{
      if(!ctl.signal.aborted){blob=URL.createObjectURL(src);setImg(blob);}
    }).catch(()=>{if(!ctl.signal.aborted)warn(true);});
    return ()=>{ctl.abort();if(blob)URL.revokeObjectURL(blob);};
  },[path,layer,requestFile,attempt]);
  const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
  const [west,south,east,north]=box||[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)];
  const cx=(west+east)/2,cy=(south+north)/2;
  const xratio=project===merc?1:Math.max(.04,Math.cos(cy*Math.PI/180));
  const ratio=Math.min((width-94)/Math.max((east-west)*xratio,project===merc?50:.01),(height-160)/Math.max(north-south,project===merc?50:.01))*zoom;
  const xy=pair=>{const [x,y]=project(pair);return [midX+(x-cx)*ratio*xratio+pan[0],midY-(y-cy)*ratio+pan[1]];};
  function center(){
    const focus=item&&outline(item).map(project);
    if(!focus?.length||!ready||(!map&&zoom<=1)){move([0,0]);return;}
    const mean=i=>focus.reduce((a,p)=>a+p[i],0)/focus.length;
    move([(cx-mean(0))*ratio*xratio,(mean(1)-cy)*ratio]);
  }
  useEffect(()=>{center();},[item?.id,layer,zoom,item?.point?.revision,cx,cy,ratio]);
  function toSvg(e){
    const svg=e.currentTarget;
    const pt=svg.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;
    return pt.matrixTransform(svg.getScreenCTM().inverse());
  }
  const position=locating&&locating.lon!==''&&locating.lat!==''&&ready?xy([locating.lon,locating.lat]):null;
  const grid=ready?Array.from({length:Math.ceil(Math.max(width/110,height/80))},(_,i)=>i):[];
  return <div className="fx-map" ref={viewport}>
    <div className="fx-layers"><select aria-label="地图图层" value={layer} onChange={e=>{pick(e.target.value);scale(1);move([0,0]);}}>
      <option value="">地块与事件</option>{maps.map(m=><option key={m.id} value={m.id}>{m.name} · {when(m.at)}</option>)}
    </select>{map&&!img&&!fail&&<small>读取底图中…</small>}{fail&&<button onClick={()=>reload(n=>n+1)}>重新读取底图</button>}</div>
    {!ready?<div className="fx-blank"><b>暂无已定位的事件</b><p>{items.length?'请选中任务，核对经纬度或登记图斑。':'暂无在办任务。'}</p></div>:
    <svg viewBox={'0 0 '+width+' '+height} role="group" aria-label="事件分布图"
      onPointerDown={e=>{if(e.target.closest('[data-mark]'))return;const a=toSvg(e);drag.current={x:a.x,y:a.y,pan};e.currentTarget.setPointerCapture(e.pointerId);}}
      onPointerMove={e=>{if(!drag.current)return;const a=toSvg(e),s=drag.current;move([s.pan[0]+a.x-s.x,s.pan[1]+a.y-s.y]);}}
      onPointerCancel={()=>{drag.current=null;}}
      onPointerUp={e=>{
        const s=drag.current;drag.current=null;
        if(!s||!locating)return;
        const a=toSvg(e);
        if(Math.hypot(a.x-s.x,a.y-s.y)>4)return;
        const x=cx+(a.x-midX-pan[0])/ratio/xratio,y=cy-(a.y-midY-pan[1])/ratio;
        const [lon,lat]=project===merc?[x/20037508.3427892*180,Math.atan(Math.sinh(y/6378137))*180/Math.PI]:[x,y];
        choose({lon:lon.toFixed(6),lat:lat.toFixed(6)});
      }}>
      {map&&img&&<image href={img} x={midX-(east-west)*ratio*xratio/2+pan[0]} y={midY-(north-south)*ratio/2+pan[1]}
        width={(east-west)*ratio*xratio} height={(north-south)*ratio} preserveAspectRatio="none"/>}
      {!map&&grid.map(i=><g key={i}><path d={'M'+(45+110*i)+' 0v'+height+' M0 '+(43+80*i)+'h'+width} stroke="#b5cec9" strokeDasharray="3 4"/>
        <text x={51+i*110} y={height-14} fontSize="12" fill="#627e7b">{numeric(cx+(45+i*110-midX-pan[0])/ratio/xratio)}°</text>
        <text x={9} y={39+i*80} fontSize="12" fill="#627e7b">{numeric(cy-(43+i*80-midY-pan[1])/ratio)}°</text></g>)}
      {[...items].sort((a,b)=>Number(a.id===item?.id)-Number(b.id===item?.id)).map(t=>{
        const shape=outline(t).map(xy);
        if(!shape.length)return null;
        const mean=i=>shape.reduce((v,p)=>v+p[i],0)/shape.length;
        const x=mean(0),y=mean(1),active=t.id===item?.id,color=t.urgent?'#c93335':active?'#0865c4':'#0c7964';
        return <g key={t.id} data-mark="" role="button" tabIndex={0} aria-label={'定位'+t.title} style={{cursor:'pointer'}}
          onClick={()=>select(t.id)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();select(t.id);}}}>
          {t.boundary.length>0&&<polygon points={t.boundary.map(p=>xy(p).join(',')).join(' ')} stroke={color}
            strokeWidth={active?3:2} fill={color} fillOpacity=".16" strokeDasharray={t.area==='批准范围'?'7 3':''}/>}
          {active&&<circle cx={x} cy={y} r="25" fill={color} fillOpacity=".15"/>}
          <circle cx={x} cy={y} r={active?13:10} fill={color} stroke="white" strokeWidth="3"/>
          {active&&<g transform={'translate('+Math.min(width-120,Math.max(120,x))+' '+(y-50)+')'}><rect x="-116" width="232" height="29" rx="6" fill="#173b50"/>
            <text fill="white" fontSize="15" y="20" textAnchor="middle">{t.title.length>13?t.title.slice(0,13)+'…':t.title}</text></g>}
        </g>;
      })}
      {position&&<path transform={'translate('+position.join(' ')+')'} d="M-18 0h36 M0 -18v36" stroke="#cd5400" strokeWidth="3"/>}
    </svg>}
    {ready&&<div className="fx-tools"><button aria-label="地图放大一级" onClick={()=>scale(z=>Math.min(512,z*2))}>＋</button>
      <button aria-label="地图缩小一级" onClick={()=>scale(z=>Math.max(0.125,z/2))}>−</button>
      <button onClick={()=>{move([0,0]);scale(1);}}>全域</button></div>}
  </div>;
}

export default function IndustryScene({mode,path,requestJSON,requestFile,task,onClose,open,alertRevision}){
  const [selected,pick]=useState(task?.id),[offset,page]=useState(0),[version,reload]=useState(0);
  const [tab,switchTo]=useState(mode),[large,expand]=useState(false),[locating,choose]=useState(null);
  const ref=useRef(null);
  useEffect(()=>{const el=ref.current;el.showModal();return ()=>el.close();},[]);
  const refresh=()=>reload(n=>n+1);
  // Refresh the list without unmounting the map or a draft. Defer background
  // reads while the operator is editing coordinates or talking to the assistant.
  const [revision,sync]=useState(alertRevision);
  useEffect(()=>{
    if(tab==='map'&&!locating)sync(alertRevision);
  },[alertRevision,tab,locating]);
  const {data,error}=useRemote(requestJSON,path+'/situation?offset='+offset+(task?.id?'&focus='+task.id:''),version,revision);
  const items=data?.items||[],item=items.find(t=>t.id===selected)||items[0];
  useEffect(()=>{if(item&&!selected)pick(item.id);},[item,selected]);
  function select(id){pick(id);choose(null);}
  function next(n){select(null);page(offset+n);}
  function go(){onClose();open(item.id);}
  async function save(value){
    await requestJSON(path+'/tasks/'+item.id+'/place',{method:'POST',body:JSON.stringify(value)});
    choose(null);refresh();
  }
  const pane=tab==='chat'?'业务助手':'态势地图';
  return <dialog ref={ref} aria-label="事件与办理" onCancel={onClose}
    className={'fx-scene '+(tab==='chat'?'fx-side ':'')+(large?'fx-large':'')}>
    <div className="fx-bar">
      <button aria-pressed={tab==='map'} onClick={()=>switchTo('map')}>态势地图</button>
      <button aria-pressed={tab==='chat'} onClick={()=>switchTo('chat')}>业务助手</button>
      <button aria-label={large?'还原'+pane:'全屏'+pane} onClick={()=>expand(!large)}>{large?'还原':'全屏'}</button>
      <button onClick={onClose}>关闭</button>
    </div>
    {error?<div className="fx-blank" role="alert">{error} <button onClick={refresh}>重试</button></div>:
      !data?<div className="fx-blank" role="status">正在读取事件…</div>:
      <div className="fx-stage">
        <div className="fx-list">
          <header><b>事件清单</b><button onClick={refresh}>更新</button></header>
          <select aria-label="当前事件" value={item?.id||''} onChange={e=>select(e.target.value)}>
            {items.map(t=><option key={t.id} value={t.id}>{t.title} · {t.subject}</option>)}
          </select>
          <div className="fx-rows">
            {items.map(t=><button key={t.id} aria-pressed={t.id===item.id} onClick={()=>select(t.id)}>
              <strong>{t.urgent&&<em>紧急</em>}{t.title}</strong>
              <small>{t.subject} · {t.area||(!t.point?'未定位':'已定位')}</small>
              <span>{t.current_step_name} · {state(t)}</span>
            </button>)}
          </div>
          {(offset>0||data.has_more)&&<div className="fx-pages">
            <button disabled={!offset} onClick={()=>next(-50)}>上一页</button>
            <span>{1+offset/50}</span><button disabled={!data.has_more} onClick={()=>next(50)}>下一页</button>
          </div>}
        </div>
        {!item?<div className="fx-blank">当前没有在办事件。</div>:<>
          <section className="fx-geo" hidden={tab!=='map'}>
            <SceneMap maps={data.maps} {...{items,item,select,path,requestFile,locating,choose}}/>
            {locating?<Position {...{item,save,locating,choose}} cancel={()=>choose(null)}/>:
              <div className="fx-info">
                <div><b>{item.title} · {item.current_step_name}</b>
                  <small>{item.subject}　{item.area} {item.point?
                    numeric(item.point.lon)+'°, '+numeric(item.point.lat)+'° · '+item.point.reason:!item.area&&'未定位'}</small></div>
                {item.can_locate&&<button onClick={()=>choose({lon:item.point?.lon??'',lat:item.point?.lat??''})}>核对位置</button>}
                <button className="ia-primary" onClick={go}>查看事件</button>
              </div>}
          </section>
          <section className="fx-talk" hidden={tab!=='chat'}>
            <Assistant key={item.id} {...{item,path,requestJSON,refresh,go}}/>
          </section>
        </>}
      </div>}
  </dialog>;
}
