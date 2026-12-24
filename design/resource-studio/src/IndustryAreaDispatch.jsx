import React,{createContext,useContext,useRef,useState} from 'react';
import {safePerson} from './industry-display.mjs';
import './industry-area-dispatch.css';

export const AreaContext=createContext(null);
const states={pending:'待签收',in_progress:'办理中',completed:'已归档'};

function TaskLink({item,open,locked}){
  const owner=safePerson(item.owner);
  return <div className="ia-area-link">
    <span><b>核查位置 {item.number}</b>
      <small>{[states[item.status]||'已派发',item.step!==states[item.status]&&item.step,owner].filter(Boolean).join(' · ')}</small>
    </span>
    <button type="button" disabled={locked} onClick={()=>open(item.task_id)}>查看核查任务</button>
  </div>;
}

function Decision({number,locked,send,request,refresh}){
  const [confirm,ask]=useState(false);
  if(request?.sending)return <span role="status">正在派发位置 {number} 的核查任务…</span>;
  if(request?.error)return <>
    <span role="alert">{request.error}</span>
    {request.retry?<button type="button" disabled={locked} onClick={()=>send(number,request.retry)}>重试派发</button>:
      <button type="button" disabled={locked} onClick={refresh}>刷新任务</button>}
  </>;
  return confirm?<><strong>为位置 {number} 另派核查任务？</strong>
    <button type="button" disabled={locked} onClick={()=>ask(false)}>取消</button>
    <button type="button" disabled={locked} className="ia-primary" onClick={()=>send(number)}>确认派发</button>
  </>:<button type="button" disabled={locked} onClick={()=>ask(true)}>单独核查位置 {number}</button>;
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
  const {incident,base,locked,open,scope,uploading,deny}=context;
  const {taskId,taskVersion,requestJSON}=incident;
  const {frame}=current;
  const pendingKey=number=>[scope,'area',taskId,taskVersion,frame,number].join(':');
  const actions=group.locations.filter(item=>Number.isInteger(item?.number)&&item.number>1&&
    regions[item.number-1]?.kind==='primary');
  const location=item=>item.task_id?item:results[pendingKey(item.number)]?.created||item;
  const linked=actions.map(location).filter(item=>item.task_id);

  async function send(number,retry){
    if(busy.current||locked||!group.token)return;
    const key=pendingKey(number);
    const update=value=>save(old=>({...old,[key]:value}));
    const body=retry||{request_id:requestId(key),version:taskVersion,frame,number,token:group.token};
    busy.current=true;
    uploading(true);
    update({sending:true});
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),20000);
    try{
      const result=await requestJSON(base+'/area-dispatch',{method:'POST',body:JSON.stringify(body),signal:controller.signal});
      if(!result?.task_id||result.number!==number||result.task_id===taskId)throw new Error();
      forget(key);
      update({created:{number,task_id:result.task_id}});
      incident.reload();
    }catch(error){
      if(error?.status===401){deny();return;}
      if([403,404,409,422].includes(error?.status)){
        forget(key);
        update({error:error.status===403?'当前无法派发，请核对办理权限。':'任务或画面已变化，请重新核对。'});
      }else update({error:'尚未确认是否派发成功。',retry:body});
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
    if(!item.task_id&&!group.token)return null;
    const go=id=>{close();open(id);};
    return <div className="ia-area-action" aria-live="polite">
      {item.task_id?<TaskLink {...{item,locked}} open={go}/>:
        <Decision key={number+':'+group.token} {...{number,send}} locked={locked||incident.busy}
          request={results[pendingKey(number)]} refresh={()=>go(taskId)}/>}
    </div>;
  }
  return {list,action};
}

export function AreaOrigin({origin,regions,base,requestFile,open,locked,Photo,stamp}){
  const {number,task_id:parent,available,observed_at:at,camera_name:name}=origin;
  const [failed,fail]=useState(false);
  const report=React.useCallback(state=>fail(state==='failed'),[]);
  const valid=available&&Number.isInteger(number)&&number>1&&regions[number-1]?.kind==='primary';
  return <section className="ia-camera-frame ia-area-origin" aria-label={'核查位置 '+number}>
    {valid&&<Photo key={base} url={base+'/area-photo'} requestFile={requestFile} label="核查画面"
      smoke={regions} initialFocus={number-1} markThumbnail onImageState={report}/>}
    <div>
      <b>核查位置 {number}</b>
      {name&&<span className="ia-camera-name">{name}</span>}
      {at&&<time dateTime={at}>{stamp(at,true)}</time>}
      {(!valid||failed)&&<small role="status">原图暂不可用</small>}
      <button type="button" disabled={locked} onClick={()=>open(parent)}>查看原任务</button>
    </div>
  </section>;
}
