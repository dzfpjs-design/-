import React,{useEffect,useRef,useState} from 'react';
import './industry-neighbor-views.css';

const labels={smoke:'有烟',clear:'未见烟',uncertain:'看不清'};
const uuid=/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/;

function valid(item){
  if(!item||!uuid.test(item.id)||!Number.isFinite(Date.parse(item.observed_at))||
      !['primary','secondary'].includes(item.kind)||!Array.isArray(item.box)||
      item.box.length!==4||!item.box.every(Number.isFinite)||
      !Number.isSafeInteger(item.version)||item.version<0||typeof item.can_review!=='boolean'||
      !(item.label===null||Object.hasOwn(labels,item.label)))return false;
  const [l,t,r,b]=item.box;
  return 0<=l&&l<r&&r<=1&&0<=t&&t<b&&b<=1;
}

function identity(item){
  return [item.id,item.observed_at,item.kind,...item.box].join('/');
}

// A timed-out write still needs an independent read to recover its outcome.
async function timedRequest(requestJSON,path,operation,options={}){
  const controller=new AbortController();
  operation.controller=controller;
  const timer=window.setTimeout(()=>controller.abort(),15000);
  try{
    return await requestJSON(path,{...options,signal:controller.signal,cache:'no-store'});
  }finally{window.clearTimeout(timer);}
}

function NeighborReview({item,base,requestFile,requestJSON,Photo,stamp,locked,finished,
    deny,setBusy,task,incident,remember,problem,report}){
  const [image,setImage]=useState('loading');
  const [editing,edit]=useState(null);
  const [changed,flag]=useState(null);
  const [saving,save]=useState('');
  const active=useRef(null);
  const url=base+'/neighbor-views/'+item.id;
  const allowed=!finished&&item.can_review;
  const disabled=locked||incident.busy||!!saving;
  const ready=image==='ready';
  const changing=editing===item.version;
  const issue=problem?.version===item.version?problem:null;
  useEffect(()=>()=>{
    if(active.current){
      active.current.controller.abort();
      active.current=null;
      setBusy(false);
    }
  },[setBusy]);

  async function request(body){
    if(disabled||active.current||(body&&(!ready||!allowed||body.version!==item.version)))return;
    const operation={};
    active.current=operation;
    setBusy(true);
    flag(null);
    save(body?'正在保存…':'正在读取…');
    const rememberIssue=(message,retry=null,hide=false)=>{
      if(hide)setImage('loading');
      report({message,version:item.version,retry,hide});
    };
    try{
      let retry=body?null:issue?.retry,hide=!!issue?.hide;
      if(body){
        try{
          const updated=await timedRequest(requestJSON,url,operation,{method:'POST',body:JSON.stringify(body)});
          if(active.current!==operation)return;
          if(!valid(updated)||identity(updated)!==identity(item)||
              updated.version<=item.version||updated.label!==body.label)throw Error();
          remember(updated);edit(null);report(null);
          if(incident.token)incident.reload();
          return;
        }catch(error){
          if(active.current!==operation)return;
          if(error.status===401){deny();return;}
          hide=[403,404].includes(error.status);
          if(hide)rememberIssue('',null,true);
          // A reply may be lost after commit. Only retry the original command
          // and only while this very version is still outstanding.
          if(!error.status||error.status>=500||[408,429].includes(error.status))retry=body;
          save('正在核对保存结果…');
        }
      }
      try{
        const fresh=await timedRequest(requestJSON,base,operation);
        if(active.current!==operation)return;
        const entries=fresh?.incident_evidence?.neighbor_views;
        const match=Array.isArray(entries)&&entries.find(value=>value?.id===item.id);
        if(fresh?.id!==task.id||fresh.version!==task.version||fresh.current_step_id!==task.current_step_id||
           !valid(match)||identity(match)!==identity(item)||match.version<item.version){
          rememberIssue('疑点画面已变化。',null,true);
          incident.reload();
          return;
        }
        remember(match);edit(null);
        if(incident.token&&match.version>item.version)incident.reload();
        if(match.version>item.version&&match.label!==(body||retry)?.label)flag(match.version);
        if(retry&&match.version===retry.version&&match.can_review){
          rememberIssue('保存结果待确认。',retry);
        }else if(body&&match.version===body.version&&match.can_review){
          rememberIssue('核对结果未保存。请重新读取。',null,hide);
        }else report(null);
      }catch(error){
        if(active.current!==operation)return;
        if([401,403,404].includes(error.status)){deny();return;}
        rememberIssue(retry?'保存结果待确认。':'暂时无法读取核对结果。',retry,hide);
      }
    }finally{
      if(active.current===operation){
        active.current=null;
        save('');setBusy(false);
      }
    }
  }

  const submit=label=>request({request_id:crypto.randomUUID(),version:item.version,label});
  return <div className="ia-camera-frame ia-neighbor-card">
    {!issue?.hide&&<Photo url={url+'/image'} {...{requestFile}} label="疑点画面"
      smoke={[{box:item.box,kind:item.kind}]} neighbor markThumbnail onImageState={setImage}/>}
    <div>
      {item.camera_name&&<span className="ia-camera-name">{item.camera_name}</span>}
      <small>拍摄 <time dateTime={item.observed_at}>{stamp(item.observed_at,true)}</time></small>
      {changed===item.version&&!changing&&<small role="status">核对结果已更新</small>}
      {item.label&&<b role="status">已核对 · {labels[item.label]}</b>}
      {saving?<span role="status">{saving}</span>:issue?<div className="ia-neighbor-actions">
        <span role="alert">{issue.message}</span>
        <button type="button" disabled={disabled} onClick={()=>request(null)}>重新读取</button>
        {issue.retry&&allowed&&<button type="button" disabled={disabled||!ready}
          onClick={()=>request(issue.retry)}>重试保存</button>}
      </div>:allowed&&<div className="ia-neighbor-actions" role="group" aria-label="核对标记位置">
        {item.label&&!changing?<button type="button" disabled={disabled||!ready}
          onClick={()=>edit(item.version)}>更正</button>:<>
          {Object.entries(labels).map(([label,text])=>
            <button type="button" key={label} disabled={disabled||!ready||label===item.label}
              onClick={()=>submit(label)}>{text}</button>)}
          {changing&&<button type="button" disabled={disabled} onClick={()=>edit(null)}>取消更正</button>}
        </>}
      </div>}
    </div>
  </div>;
}

export default function IndustryNeighborViews({incident,locked,...props}){
  const views=incident.evidence.neighbor_views;
  const [selected,select]=useState(()=>views.find?.(i=>i&&!i.label)?.id||views[0]?.id);
  const [confirmed,confirm]=useState({});
  const [issues,update]=useState({});
  const good=Array.isArray(views)&&views.every(valid)&&new Set(views.map(i=>i.id)).size===views.length;
  // Keep confirmed revisions when a poll started before the response arrived.
  // Never restore an image or permission removed from the current task.
  useEffect(()=>{
    if(!good)return;
    confirm(previous=>{
      const newer=views.filter(view=>{
        const known=previous[identity(view)];
        return !known||known.version<view.version||
          (known.version===view.version&&known.can_review!==view.can_review);
      });
      return newer.length?{...previous,...Object.fromEntries(newer.map(v=>[identity(v),v]))}:previous;
    });
  },[views,good]);
  if(!good)return <section className="ia-neighbors" aria-label="其他位置">
    <span role="alert">疑点画面暂不可用。</span>
    <button type="button" disabled={locked||incident.busy} onClick={incident.reload}>重新读取</button>
  </section>;
  const items=views.map(view=>{
    const saved=confirmed[identity(view)];
    return saved?.version>=view.version?{...saved,camera_name:view.camera_name,can_review:saved.can_review&&view.can_review}:view;
  });
  const index=Math.max(0,items.findIndex(i=>i.id===selected));
  const item=items[index],key=identity(item);
  const waiting=items.filter(x=>!x.label&&x.id!==item.id);
  function remember(view){
    confirm(old=>old[key]?.version>view.version?old:{...old,[key]:view});
  }
  return <section className="ia-neighbors" aria-label="其他位置">
    <div className="ia-bar">
      <b>{!item.label?'另一处疑点待核':'其他位置'}</b>
      {items.length>1&&<div className="ia-neighbor-actions">
        {!!waiting.length&&<button type="button" disabled={locked}
          onClick={()=>select(waiting[0].id)}>还有 {waiting.length} 处待核</button>}
        <button type="button" aria-label="上一处疑点" disabled={locked||!index}
          onClick={()=>select(items[index-1].id)}>‹</button>
        <span aria-live="polite">{index+1} / {items.length}</span>
        <button type="button" aria-label="下一处疑点" disabled={locked||index===items.length-1}
          onClick={()=>select(items[index+1].id)}>›</button>
      </div>}
    </div>
    <NeighborReview key={key} {...props} {...{incident,locked,item,remember}}
      problem={issues[key]} report={problem=>update(old=>({...old,[key]:problem}))}/>
  </section>;
}
