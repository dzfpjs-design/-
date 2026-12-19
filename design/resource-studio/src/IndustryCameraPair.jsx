import React, {useCallback, useEffect, useRef, useState} from 'react';
import './industry-camera-pair.css';

const uuid=/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/;
const label={same:'同一火情',different:'不同火情'};
const time=at=>new Date(at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',
  month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const validDecision=value=>value===null||value==='same'||value==='different';
const gap=seconds=>seconds===0?'拍摄相隔不足 1 秒':'拍摄相隔 '+seconds+' 秒';

function checked(result,taskId,pair){
  const {items,token,can_edit,decision,decided_at}=result;
  const cross=pair.cross_camera===true;
  if((result.cross_camera===true)!==cross||
     !Array.isArray(items)||![0,2].includes(items.length)||typeof can_edit!=='boolean'||
     !validDecision(decision)||typeof token!=='string'||!/^[a-f\d]{64}$/.test(token)||
     (decided_at!=null&&!Number.isFinite(Date.parse(decided_at))))throw Error();
  if(items.length){
    const order=pair.direction==='previous'?[pair.peer,taskId]:[taskId,pair.peer];
    if(items[0].frame===items[1].frame||items.some((item,i)=>item.task!==order[i]||!uuid.test(item.frame)||
       typeof item.view_changed!=='boolean'||!Number.isFinite(Date.parse(item.observed_at)))||
       (!cross&&Date.parse(items[0].observed_at)>Date.parse(items[1].observed_at)))throw Error();
  }
  return result;
}

function Compare({pair,subject,base,taskId,requestJSON,requestFile,locked,open,deny,close,update,Photo}){
  const url=base+'/camera-pairs/'+pair.peer;
  const dialog=useRef(null),pending=useRef(null);
  const [data,setData]=useState(null),[loaded,setLoaded]=useState({});
  const [error,warn]=useState(''),[retry,remember]=useState(null),[saving,save]=useState(false);
  const [status,tell]=useState('');
  const unavailable=useCallback(code=>{
    pending.current?.abort();
    pending.current=null;
    setData(null);remember(null);save(false);tell('');
    if(code===401||code===403)deny();
    else warn('当前报警画面已不可用。');
  },[deny]);

  async function request(body,checking=false){
    if(pending.current){
      if(!pending.current.checking||!body)return;
      pending.current.abort();
    }
    const ctrl=new AbortController();
    ctrl.checking=checking;
    pending.current=ctrl;
    const timer=window.setTimeout(()=>ctrl.abort(),20000);
    if(!checking){
      warn('');tell('');remember(null);
      if(body)save(true);
      else{setData(null);setLoaded({});}
    }
    try{
      const response=await requestJSON(url,{cache:'no-store',signal:ctrl.signal,
        ...(body?{method:'POST',body:JSON.stringify(body)}:{})});
      if(pending.current!==ctrl)return;
      const result=checked(response,taskId,pair);
      if(!result.items.length)setLoaded({});
      setData(result);
      update(result.decision,!!body);
      if(body){
        const applied=result.decision===(body.decision==='undo'?null:body.decision);
        tell(!applied?'标记已变化，请核对。':result.decision?'标记已保存':'已撤销标记');
      }else if(checking&&data.decision!==result.decision)tell('标记已更新。');
    }catch(e){
      if(pending.current!==ctrl)return;
      if(body&&e?.status===403){
        setData(null);warn('当前已无法标记，请刷新对比。');return;
      }
      if([401,403,404].includes(e?.status)){unavailable(e.status);return;}
      if(body&&(!e?.status||e.status>=500||[408,429].includes(e.status))){
        // Keep only the original request until the result can be confirmed.
        setData(null);setLoaded({});
        remember(body);warn('保存结果待确认。');
      }else{
        setData(null);
        warn(e?.status===409?'报警记录已更新，请重新核对。':body?'标记未保存，请刷新后重试。':'暂时无法读取报警画面。');
      }
    }finally{
      window.clearTimeout(timer);
      if(pending.current===ctrl){pending.current=null;save(false);}
    }
  }

  useEffect(()=>{
    const node=dialog.current;
    node.showModal();
    request();
    return ()=>{
      pending.current?.abort();pending.current=null;
      node.close();
    };
  },[url]);
  // Recheck each task's photo permissions even when a saved relationship
  // remains visible after one of the two grants has been revoked.
  useEffect(()=>{
    if(!data||saving||retry)return;
    const timer=window.setTimeout(()=>request(null,true),10000);
    return ()=>window.clearTimeout(timer);
  },[data,saving,retry]);
  const ready=data?.items.length===2&&data.items.every(item=>loaded[item.task]===item.frame);
  const cross=pair.cross_camera===true;
  // The API returns intake order. Keep the selected case on the left even
  // when the two cameras captured their frames in the opposite order.
  const items=data?.items||[];
  const views=cross&&items[0]?.task===pair.peer?[...items].reverse():items;
  function mark(decision){
    if(locked||saving||retry||!data?.can_edit||(!ready&&decision!=='undo'))return;
    request({request_id:crypto.randomUUID(),token:data.token,decision});
  }
  return <dialog ref={dialog} className="ia-pair-dialog" aria-label="报警画面对比" data-cross-camera={cross||undefined}
    onCancel={e=>{e.stopPropagation();if(saving)e.preventDefault();}}
    onClose={e=>{if(e.target===e.currentTarget&&!e.currentTarget.open)close();}}>
    <div className="ia-pair-head">
      <div><h2>{cross?'跨机位报警对比':'报警画面对比'}</h2>
        <small>{subject} · {cross?gap(pair.seconds):'相隔 '+pair.seconds+' 秒'}</small>
      </div>
      <button type="button" disabled={saving} onClick={()=>dialog.current.close()}>关闭对比</button>
    </div>
    {!data&&!error&&<div role="status">正在读取画面…</div>}
    {data&&(data.items.length?<div className="ia-pair-grid">
      {views.map(({task,frame,observed_at,view_changed,camera_name,smoke_regions},i)=>{
        const name=cross?(task===taskId?'当前报警':'其他机位报警'):(i?'较晚报警':'较早报警');
        return <section className="ia-pair-pane" key={task+frame}>
          <div className="ia-pair-caption"><b>{name}</b>{!cross&&task===taskId&&<span>当前</span>}
            {view_changed&&<strong>视野待核</strong>}
            <time dateTime={observed_at}>{cross&&'拍摄 '}{time(observed_at)}</time>
            {cross&&typeof camera_name==='string'&&camera_name.trim()&&
              <small className="ia-pair-camera">{camera_name}</small>}
          </div>
          <Photo url={base.slice(0,-taskId.length)+task+'/frames/'+frame} requestFile={requestFile}
            label={name+'画面'} onLoaded={()=>setLoaded(old=>({...old,[task]:frame}))}
            smoke={smoke_regions} onUnavailable={unavailable}/>
        </section>;
      })}
    </div>:<div className="ia-pair-notice">暂无可对比的原图。</div>)}
    {error&&<div className="ia-pair-tools">
      <span role="alert">{error}</span>
      {retry&&<button type="button" disabled={locked||saving} onClick={()=>request(retry)}>重试保存</button>}
      <button type="button" disabled={locked||saving} onClick={()=>request()}>刷新对比</button>
    </div>}
    {data&&<div className="ia-pair-tools">
      {cross&&!data.decision&&<b className="ia-pair-pending">待核</b>}
      {data.decision&&<b>{label[data.decision]}{data.decided_at&&' · '+time(data.decided_at)}</b>}
      {data.can_edit&&!retry&&(data.decision?
        <button type="button" disabled={locked||saving} onClick={()=>mark('undo')}>撤销标记</button>:
        data.items.length>0&&Object.entries(label).map(([value,text])=>
          <button key={value} type="button" disabled={!ready||locked||saving} onClick={()=>mark(value)}>{text}</button>))}
      {(!data.items.length&&!error)&&<button type="button" disabled={locked||saving} onClick={()=>request()}>刷新对比</button>}
      <span role="status">{saving?'正在保存…':status}</span>
      <button className="ia-pair-open" type="button" disabled={locked||saving}
        onClick={()=>{dialog.current.close();open(pair.peer);}}>{cross?'查看其他机位报警':'查看另一次报警'}</button>
    </div>}
  </dialog>;
}

export default function IndustryCameraPair({incident,taskId,base,locked,finished,...props}){
  const [peer,select]=useState(null);
  const [confirmed,remember]=useState({});
  const pairs=incident.evidence.camera_pairs;
  if(!Array.isArray(pairs)||!uuid.test(taskId)||!base.endsWith('/tasks/'+taskId))return null;
  const options=pairs.filter(pair=>uuid.test(pair?.peer)&&pair.peer!==taskId&&
    (pair.cross_camera===undefined||typeof pair.cross_camera==='boolean')&&
    ['previous','next'].includes(pair.direction)&&Number.isInteger(pair.seconds)&&pair.seconds>=0&&validDecision(pair.decision));
  const local=options.filter(pair=>!pair.cross_camera);
  const other=options.filter(pair=>pair.cross_camera);
  const current=options.find(item=>item.peer===peer);
  function update(decision,saved){
    if(finished){
      // Archived tasks do not poll. Keep the last server answer on their card.
      remember(old=>({...old,[peer]:decision}));
    }else if(saved)incident.reload();
  }
  function launch(pair,index){
    const decision=label[Object.hasOwn(confirmed,pair.peer)?confirmed[pair.peer]:pair.decision];
    return <button type="button" className="ia-pair-launch" key={pair.peer}
      data-cross-camera={pair.cross_camera||undefined} disabled={locked} aria-haspopup="dialog"
      onClick={()=>select(pair.peer)}>
      {pair.cross_camera?'对比其他机位报警'+(other.length>1?' '+(index+1):''):
        pair.direction==='previous'?'对比上次报警':'对比下次报警'}
      <span>{pair.cross_camera?(decision||'待核')+' · '+gap(pair.seconds):decision||'相隔 '+pair.seconds+' 秒'}</span>
    </button>;
  }
  return <div className="ia-pair-links">
    {local.map(launch)}
    {other.map(launch)}
    {current&&<Compare key={base+peer} {...props} {...{taskId,base,locked}}
      pair={current} update={update} close={()=>select(null)}/>}
  </div>;
}
