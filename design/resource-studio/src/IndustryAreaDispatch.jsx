import React,{createContext,useContext,useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Photo as PairPhoto,usePhoto,viewport} from './IndustryFireOnset';
import {safePerson} from './industry-display.mjs';
import './industry-area-dispatch.css';

export const AreaContext=createContext(null);
const states={pending:'待签收',in_progress:'办理中',completed:'已归档'};

function progress(item){
  return [states[item.status]||'已派发',item.step!==states[item.status]&&item.step,
    safePerson(item.owner)].filter(Boolean).join(' · ');
}

function TaskLink({item,open,locked,children}){
  return <div className="ia-area-link">
    <span><b>核查位置 {item.number}</b>
      <small>{item.linked&&'已沿用 · '}{progress(item)}</small>
    </span>
    <button type="button" disabled={locked} onClick={()=>open(item.task_id,!!item.linked)}>查看核查任务</button>
    {children}
  </div>;
}

function interval(seconds){
  const total=Math.round(Math.abs(seconds));
  if(!total)return '同一时刻拍摄';
  const m=Math.floor(total/60),s=total%60;
  return '相隔 '+[m&&m+' 分',s&&s+' 秒'].filter(Boolean).join(' ');
}

// A crop for comparing the same part of two pictures, never a map coordinate.
function PriorPhoto({url,box,requestFile,ready}){
  const [source,load]=useState(''),[failed,fail]=useState(false),[attempt,retry]=useState(0);
  const [full,expand]=useState(false);
  useEffect(()=>{
    const ctrl=new AbortController();
    let active=true,objectURL;
    const timer=setTimeout(()=>ctrl.abort(),15000);
    ready(false);fail(false);load('');
    requestFile(url,{cache:'no-store',signal:ctrl.signal}).then(res=>res.blob()).then(blob=>{
      if(active){objectURL=URL.createObjectURL(blob);load(objectURL);}
    }).catch(()=>{if(active)fail(true);}).finally(()=>clearTimeout(timer));
    return ()=>{
      active=false;clearTimeout(timer);ctrl.abort();
      if(objectURL)URL.revokeObjectURL(objectURL);
    };
  },[requestFile,url,attempt,ready]);
  if(failed)return <button type="button" className="ia-area-retry" onClick={()=>retry(n=>n+1)}>重试加载上次画面</button>;
  if(!source)return <small>读取上次画面…</small>;
  const [l,t,r,b]=box;
  const zoom=full?1:Math.max(1,Math.min(8,.56/Math.max(r-l,b-t)));
  const shift=mid=>Math.max(1-zoom,Math.min(0,.5-mid*zoom));
  const x=shift((l+r)/2),y=shift((t+b)/2),pct=n=>100*n+'%';
  return <button type="button" className="ia-area-shot" aria-label={full?'放大上次位置':'查看上次全图'}
    aria-pressed={full} onClick={()=>expand(!full)}>
    <img src={source} alt="上次核查画面" onLoad={()=>ready(true)} onError={()=>{ready(false);fail(true);}}
      style={{transform:'translate('+pct(x)+','+pct(y)+') scale('+zoom+')'}}/>
    <i aria-hidden="true" style={{left:pct(x+zoom*l),top:pct(y+zoom*t),width:pct(zoom*(r-l)),height:pct(zoom*(b-t))}}/>
  </button>;
}

const uuid=/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i;
function validMatch(item){
  const box=item.box;
  if(!uuid.test(item.task_id)||!uuid.test(item.source_task_id)||!uuid.test(item.frame)||
    !item.token||!Number.isFinite(item.seconds)||!Array.isArray(box)||box.length!==4||!box.every(Number.isFinite))return false;
  const [l,t,r,b]=box;
  return l>=0&&t>=0&&r<=1&&b<=1&&l<r&&t<b;
}

function Decision({item,locked,send,request,refresh,base,frame,requestFile,open,canChange}){
  const [confirm,ask]=useState(''),[ready,acknowledge]=useState(false);
  const {number,match}=item;
  if(request?.sending)return <span role="status">正在提交位置 {number} 的核查安排…</span>;
  if(request?.error)return <>
    <span role="alert">{request.error}</span>
    {request.retry?<button type="button" disabled={locked} onClick={()=>send(item,request.retry.decision,request.retry)}>
      {request.retry.decision==='link'?'重试沿用':request.retry.decision==='unlink'?'重试撤销':'重试派发'}
    </button>:<button type="button" disabled={locked} onClick={refresh}>刷新任务</button>}
  </>;
  if(item.task_id&&!item.linked)return <TaskLink {...{item,open,locked}}/>;
  const question=confirm==='link'?'将位置 '+number+' 交给已有任务核查？':
    confirm==='unlink'?'解除位置 '+number+' 的关联，保留已有任务？':'为位置 '+number+' 另派核查任务？';
  const verify=confirm&&<>
    <strong>{question}</strong>
    <button type="button" disabled={locked} onClick={()=>ask('')}>取消</button>
    <button type="button" disabled={locked||(confirm==='link'&&!ready)} className="ia-primary" onClick={()=>send(item,confirm)}>
      {confirm==='link'?'确认沿用':confirm==='unlink'?'确认撤销':'确认派发'}
    </button>
  </>;
  if(item.linked)return <>
    <TaskLink {...{item,open,locked}}>
      {canChange&&item.undo_token&&!confirm&&<button type="button" disabled={locked} onClick={()=>ask('unlink')}>撤销关联</button>}
    </TaskLink>
    {canChange&&item.undo_token&&verify}
  </>;
  if(!match)return canChange&&(verify||<button type="button" disabled={locked} onClick={()=>ask('new')}>单独核查位置 {number}</button>);
  if(!validMatch(match))return <button type="button" disabled={locked} onClick={refresh}>重新核对已有任务</button>;
  const url=base+'/area-reference/'+frame+'/'+number+'/'+match.frame;
  return <div className="ia-area-match">
    <PriorPhoto {...{url,requestFile}} box={match.box} ready={acknowledge}/>
    <div className="ia-area-prior">
      <b>同一机位有相近疑点</b>
      <small>上次画面 · {interval(match.seconds)}</small>
      <small>{progress(match)}</small>
    </div>
    <div className="ia-area-options">
      {verify||<>
        <button type="button" disabled={locked} onClick={()=>open(match.task_id,true)}>查看已有任务</button>
        {canChange&&<>
          <button type="button" disabled={locked} onClick={()=>ask('dispatch')}>另派核查</button>
          <button type="button" className="ia-primary" disabled={locked||!ready} onClick={()=>ask('link')}>沿用核查</button>
        </>}
      </>}
    </div>
  </div>;
}

// Preserve an uncertain submission across closing the photo or reloading the
// page. The only stored value is the idempotency key, never the photo or token.
function requestId(key){
  let id;
  try{id=sessionStorage.getItem(key);}catch{}
  if(!id){
    id=crypto.randomUUID();
    try{sessionStorage.setItem(key,id);}catch{}
  }
  return id;
}
function forget(key){
  try{sessionStorage.removeItem(key);}catch{}
}

export function useAreaDispatch(current,regions){
  const context=useContext(AreaContext);
  const [results,save]=useState({});
  const busy=useRef(false);
  const group=current.area_dispatch;
  if(!context||!Array.isArray(group?.locations))return {};
  const {incident,base,locked,open,scope,uploading,deny,requestFile}=context;
  const {taskId,taskVersion,requestJSON}=incident;
  const {frame}=current;
  const pendingKey=number=>[scope,'area',taskId,taskVersion,frame,number].join(':');
  const actions=group.locations.filter(item=>Number.isInteger(item?.number)&&item.number>1&&
    regions[item.number-1]?.kind==='primary');
  // Only bridge the short gap between an acknowledged write and the next
  // GET. A refreshed response may remove a link or revoke access entirely.
  const location=item=>{
    const saved=results[pendingKey(item.number)];
    return saved?.row===item&&saved.created?saved.created:item;
  };
  const linked=actions.map(location).filter(item=>item.task_id);

  async function send(row,decision,retry){
    if(busy.current||locked||!group.token)return;
    const {number,match,undo_token:undo}=row;
    const key=pendingKey(number);
    const idKey=decision&&decision!=='new'?key+':'+decision:key;
    const update=value=>save(old=>({...old,[key]:{...value,row}}));
    const extra=decision==='unlink'?{decision,match_token:undo}:match?{decision,match_token:match.token}:{};
    const body=retry||{request_id:requestId(idKey),version:taskVersion,frame,number,token:group.token,...extra};
    busy.current=true;
    uploading(true);
    update({sending:true});
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),20000);
    try{
      const result=await requestJSON(base+'/area-dispatch',{method:'POST',body:JSON.stringify(body),signal:controller.signal});
      if(!uuid.test(result?.task_id)||result.number!==number||result.task_id===taskId||
        !!result.linked!==(decision==='link')||!!result.removed!==(decision==='unlink')||
        (decision==='link'&&result.task_id!==match?.task_id)||
        (decision==='unlink'&&result.task_id!==row.task_id))throw new Error();
      forget(idKey);
      if(result.removed)update({created:{number,removed:true}});
      else update({created:{number,task_id:result.task_id,linked:!!result.linked}});
      incident.reload();
    }catch(error){
      if(error?.status===401){deny();return;}
      if([403,404,409,422].includes(error?.status)){
        forget(idKey);
        update({error:error.status===403?'当前无法办理，请核对办理权限。':'任务或画面已变化，请重新核对。'});
      }else update({error:decision==='link'?'尚未确认是否已沿用。':decision==='unlink'?'尚未确认是否已撤销。':
        '尚未确认是否派发成功。',retry:body});
    }finally{
      clearTimeout(timer);
      busy.current=false;
      uploading(false);
    }
  }

  const list=linked.length>0&&<div className="ia-area-list" aria-label="已派核查">
    {linked.map(item=><TaskLink key={item.number} {...{item,open,locked}}/>)}
  </div>;
  function action(number,close){
    const row=actions.find(item=>item.number===number);
    if(!row)return null;
    const item=location(row);
    if(!item.task_id&&!group.token&&!item.match)return null;
    const go=(id,fromAlarm)=>{close();open(id,fromAlarm);};
    const request=results[pendingKey(number)];
    const unchanged=request?.row?.task_id===item.task_id&&request?.row?.match?.token===item.match?.token&&
      request?.row?.undo_token===item.undo_token;
    return <div className="ia-area-action" aria-live="polite">
      {item.removed?<span role="status">已撤销关联</span>:
        <Decision key={[number,group.token,item.task_id,item.match?.token,item.undo_token].join(':')}
          {...{item,send,base,frame,requestFile}} open={go} canChange={!!group.token} locked={locked||incident.busy}
          request={unchanged?request:null} refresh={()=>go(taskId)}/>}
    </div>;
  }
  return {list,action};
}

function AreaPair({base,origin,requestFile,retry}){
  const later=origin.followup;
  const url=base+'/area-reference/'+origin.frame+'/'+origin.number+'/'+later.frame;
  const original=usePhoto(base+'/area-photo',requestFile);
  const next=usePhoto(url,requestFile);
  const [l,t,r,b]=later.box;
  const scale=[8,4,2].find(k=>Math.max(r-l,b-t)*k<=.82)||1;
  const focus=()=>viewport(scale,(l+r)/2,(t+b)/2);
  const [view,move]=useState(focus);
  const [marks,show]=useState(true);
  const mismatch=original.ratio&&next.ratio&&Math.abs(original.ratio-next.ratio)>.001;
  const ready=!!(original.ratio&&next.ratio&&!mismatch);
  if(original.denied||next.denied)return <div role="alert" className="ifo-retry">
    画面已不可用或无权查看
    <button type="button" onClick={retry}>重新加载</button>
  </div>;
  const shared={alarm:origin.observed_at,view:ready?view:viewport(1),move,ready,
    region:ready&&marks?later.box:null};
  return <>
    <div className="ifo-tools">
      <div role="group" aria-label="同步缩放">
        {[1,2,4,8].map(k=><button key={k} type="button" disabled={!ready} aria-pressed={shared.view.k===k}
          onClick={()=>move(k===1?viewport(1):viewport(k,view.x,view.y))}>{k===1?'全图':k+'×'}</button>)}
      </div>
      <div>
        <button type="button" disabled={!ready} onClick={()=>{move(focus());show(true);}}>放大上次位置</button>
        <button type="button" disabled={!ready} onClick={()=>show(!marks)}>{marks?'隐藏标记':'显示标记'}</button>
      </div>
      {!!mismatch&&<span role="alert">画面比例不同，仅显示全图</span>}
    </div>
    <div className="ifo-pair">
      <PairPhoto title="核查原图" photo={original} at={origin.observed_at} guide={'核查位置 '+origin.number} {...shared}/>
      <PairPhoto title="后续画面" photo={next} at={later.observed_at} guide="上次位置" other
        jump={shared.region&&<span className="ia-area-prior-mark">上次位置</span>} {...shared}/>
    </div>
  </>;
}

function Followup({origin,base,requestFile,locked}){
  const [opened,toggle]=useState(false);
  const [attempt,retry]=useState(0);
  const dialog=useRef(null);
  const gap=origin.followup.seconds?interval(origin.followup.seconds):'相隔不到 1 秒';
  return <div className="ia-area-followup">
    <small>后续画面 · {gap}</small>
    <button type="button" aria-haspopup="dialog" disabled={locked} onClick={()=>{
      toggle(true);dialog.current.showModal();
    }}>前后对照</button>
    {createPortal(<dialog className="ifo-dialog ia-area-compare" ref={dialog} aria-label="前后画面对照"
      onCancel={e=>e.stopPropagation()} onClose={e=>{if(!e.currentTarget.open)toggle(false);}}>
      <header>
        <div><h2>核查位置 {origin.number}</h2><span>{gap} · 北京时间</span></div>
        <button type="button" onClick={()=>dialog.current.close()}>关闭</button>
      </header>
      {opened&&<AreaPair key={attempt} {...{base,origin,requestFile}} retry={()=>retry(n=>n+1)}/>}
    </dialog>,document.body)}
  </div>;
}

export function AreaOrigin({origin,regions,base,requestFile,open,locked,Photo,stamp}){
  const {number,task_id:parent,available,observed_at:at,camera_name:name}=origin;
  const [failed,fail]=useState(false);
  const report=React.useCallback(state=>fail(state==='failed'),[]);
  const valid=available&&Number.isInteger(number)&&number>1&&regions[number-1]?.kind==='primary';
  const later=origin.followup;
  const compare=valid&&later&&uuid.test(origin.frame)&&uuid.test(later.source_task_id)&&uuid.test(later.frame)&&
    Number.isFinite(later.seconds)&&later.seconds>=0&&Date.parse(later.observed_at)>Date.parse(at)&&
    Array.isArray(later.box)&&later.box.length===4&&later.box.every((n,i)=>n===regions[number-1].box[i]);
  return <section className="ia-camera-frame ia-area-origin" aria-label={'核查位置 '+number}>
    {valid&&<Photo key={base} url={base+'/area-photo'} requestFile={requestFile} label="核查画面"
      smoke={regions} initialFocus={number-1} markThumbnail onImageState={report}/>}
    <div>
      <b>核查位置 {number}</b>
      {name&&<span className="ia-camera-name">{name}</span>}
      {at&&<time dateTime={at}>{stamp(at,true)}</time>}
      {(!valid||failed)&&<small role="status">原图暂不可用</small>}
      <button type="button" disabled={locked} onClick={()=>open(parent)}>查看原任务</button>
      {compare&&<Followup key={later.source_task_id+':'+later.frame} {...{origin,base,requestFile,locked}}/>}
    </div>
  </section>;
}

export function AreaFollowups({items,open,locked}){
  if(!Array.isArray(items)||!items.length)return null;
  return <section className="ia-area-followups" aria-label="沿用本次核查的报警">
    {items.map(({task_id:id,number,...detail})=><div className="ia-area-link" key={id+':'+number}>
      <span><b>后续报警 · 位置 {number}</b><small>{progress(detail)}</small></span>
      <button type="button" disabled={locked} onClick={()=>open(id)}>查看后续报警</button>
    </div>)}
  </section>;
}
