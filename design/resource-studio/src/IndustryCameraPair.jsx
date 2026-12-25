import React, {useCallback, useEffect, useRef, useState} from 'react';
import './industry-camera-pair.css';

const uuid=/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/;
const label={same:'同一火情',different:'不同火情'};
const time=(at,precise=false)=>new Date(at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',
  month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,
  ...(precise?{fractionalSecondDigits:3}:{})});
const validDecision=value=>value===null||value==='same'||value==='different';
const milliseconds=ms=>Number.isInteger(ms)&&ms>=0&&ms<1000;
const gap=(seconds,ms)=>seconds===0?
  milliseconds(ms)?ms===0?'画面相隔不足 1 毫秒':'画面相隔 '+ms+' 毫秒':'画面相隔不足 1 秒':
  '画面相隔 '+seconds+' 秒';

function checked(result,taskId,pair){
  const {items,token,can_edit,decision,decided_at}=result;
  const cross=result.cross_camera===true;
  const reversed=result.capture_reversed===true;
  if((!pair.restoreOnly&&(pair.cross_camera===true)!==cross)||
     (!pair.restoreOnly&&(pair.capture_reversed===true)!==reversed)||
     (reversed&&cross)||(result.capture_reversed!==undefined&&typeof result.capture_reversed!=='boolean')||
     !Array.isArray(items)||![0,2].includes(items.length)||typeof can_edit!=='boolean'||
     !validDecision(decision)||typeof token!=='string'||!/^[a-f\d]{64}$/.test(token)||
     (decided_at!=null&&!Number.isFinite(Date.parse(decided_at))))throw Error();
  const order=pair.direction==='previous'?[pair.peer,taskId]:[taskId,pair.peer];
  const group=result.dispatch;
  if(group&&(group.primary!==order[0]||group.secondary!==order[1]||
    !['joined','available'].includes(group.state)||typeof group.can_change!=='boolean'||decision!=='same'))throw Error();
  if(items.length){
    if(items[0].frame===items[1].frame||items.some((item,i)=>item.task!==order[i]||!uuid.test(item.frame)||
       typeof item.view_changed!=='boolean'||!Number.isFinite(Date.parse(item.observed_at))||
       (item.view_reason!=null&&(!item.view_changed||!['changed','unverified'].includes(item.view_reason))))||
       (!cross&&Date.parse(items[reversed?1:0].observed_at)>Date.parse(items[reversed?0:1].observed_at)))throw Error();
    // JS truncates to milliseconds, while the camera receipts retain microseconds.
    if(result.camera_gap_ms!=null&&(cross||!milliseconds(result.camera_gap_ms)||
        Math.abs(Math.abs(Date.parse(items[0].observed_at)-Date.parse(items[1].observed_at))-result.camera_gap_ms)>1))
      throw Error();
  }
  return result;
}

function Compare(props){
  const dialog=useRef(null);
  useEffect(()=>{
    const node=dialog.current;
    node.showModal();
    return ()=>node.close();
  },[]);
  return <dialog ref={dialog} className="ia-pair-dialog" aria-label="报警画面对比"
    data-cross-camera={props.pair.cross_camera||undefined}
    onCancel={e=>e.stopPropagation()}
    onClose={e=>{if(e.target===e.currentTarget&&!e.currentTarget.open)props.close();}}>
    {/* A new pair must acquire its own images, permissions, token and retry state. */}
    <PairReview key={props.pair.peer} {...props} dialog={dialog}/>
  </dialog>;
}

function PairReview({pair,subject,base,taskId,requestJSON,requestFile,locked,open,deny,close,update,
  Photo,dispatchChanged,dirty,dialog,adjacent,choose}){
  const url=base+'/camera-pairs/'+pair.peer;
  const pending=useRef(null);
  const [data,setData]=useState(null),[loaded,setLoaded]=useState({});
  const [error,warn]=useState(''),[retry,remember]=useState(null),[saving,save]=useState(false);
  const [status,tell]=useState('');
  const [confirm,ask]=useState(null);
  const unavailable=useCallback(code=>{
    pending.current?.abort();
    pending.current=null;
    setData(null);remember(null);save(false);tell('');ask(null);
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
      warn('');tell('');remember(null);ask(null);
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
      if(body?.decision==='join'||body?.decision==='split'){
        const joined=result.dispatch?.state==='joined';
        if(joined!==(body.decision==='join')){
          tell('处置方式已变化，请重新核对。');return;
        }
        const primary=pair.direction==='previous'?pair.peer:taskId;
        close();
        dispatchChanged(joined?primary:(primary===taskId?pair.peer:taskId),joined);
        return;
      }
      if(pair.restoreOnly&&!checking&&!body&&result.dispatch?.state==='joined'&&result.dispatch.can_change)
        ask({action:'split',token:result.token});
      if(checking&&confirm&&confirm.token!==result.token){
        ask(null);tell('报警记录已更新，请重新核对。');
      }
      update(result.decision,!!body);
      if(body){
        const applied=result.decision===(body.decision==='undo'?null:body.decision);
        tell(!applied?'标记已变化，请核对。':result.decision?'标记已保存':'已撤销标记');
      }else if(checking&&data.decision!==result.decision)tell('标记已更新。');
    }catch(e){
      if(pending.current!==ctrl)return;
      if(body&&e?.status===403){
        setData(null);warn('办理权限已变化，请刷新对比。');return;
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
    dialog.current.scrollTop=0;
    request();
    return ()=>{
      pending.current?.abort();pending.current=null;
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
  const cross=data?data.cross_camera===true:pair.cross_camera===true;
  const joined=data?.dispatch?.state==='joined';
  const changeable=data?.dispatch?.can_change&&dispatchChanged;
  const action=joined?'split':'join';
  const confirming=changeable&&confirm?.action===action&&confirm.token===data.token;
  useEffect(()=>{
    const node=dialog.current;
    function cancel(event){
      if(event.target!==node||(!saving&&!confirming))return;
      event.preventDefault();
      if(!saving)ask(null);
    }
    node.addEventListener('cancel',cancel);
    return ()=>node.removeEventListener('cancel',cancel);
  },[dialog,saving,confirming]);
  const blocked=locked||saving||!!retry||dirty||(!joined&&!ready);
  function change(){
    if(blocked||!changeable)return;
    if(!confirming){ask({action,token:data.token});tell('');return;}
    request({request_id:crypto.randomUUID(),token:confirm.token,decision:action});
  }
  // Sort photos from a single camera by capture time. Keep the original intake
  // order in items for confirmation, ownership, deadlines and audit.
  const items=data?.items||[];
  const reversed=data?data.capture_reversed===true:pair.capture_reversed===true;
  const interval=items.length===2?Math.abs(Date.parse(items[0].observed_at)-Date.parse(items[1].observed_at)):null;
  const precise=!cross&&interval!==null&&interval<2000;
  const views=(cross?items[0]?.task===pair.peer:reversed)?[...items].reverse():items;
  const elapsed=milliseconds(data?.camera_gap_ms)?gap(0,data.camera_gap_ms):
    precise?interval===0?'画面相隔不足 1 毫秒':'画面相隔 '+interval+' 毫秒':gap(pair.seconds,pair.camera_gap_ms);
  function mark(decision){
    if(locked||saving||retry||!data?.can_edit||(!ready&&decision!=='undo'))return;
    request({request_id:crypto.randomUUID(),token:data.token,decision});
  }
  return <>
    <div className="ia-pair-head">
      <div><h2>{cross?'跨机位报警对比':'报警画面对比'}</h2>
        <small>{subject}{reversed&&' · 较早画面后到'}
          {Number.isInteger(pair.seconds)&&' · '+elapsed}</small>
      </div>
      {adjacent&&<nav className="ia-pair-switch" aria-label="同机位连续报警">
        {adjacent.map(item=><button key={item.peer} type="button" aria-pressed={pair.peer===item.peer}
          disabled={locked||saving||!!retry||confirming||(!data&&!error)}
          onClick={()=>choose(item.peer)}>{item.direction==='previous'?'上一组':'下一组'}</button>)}
      </nav>}
      <button type="button" disabled={saving} onClick={()=>dialog.current.close()}>关闭对比</button>
    </div>
    {!data&&!error&&<div role="status">正在读取画面…</div>}
    {data&&(data.items.length?<div className="ia-pair-grid">
      {views.map(({task,frame,observed_at,view_changed,view_reason,camera_name,smoke_regions},i)=>{
        const name=cross?(task===taskId?'当前报警':'其他机位报警'):
          reversed?(i?'先接警':'后接警'):(i?'较晚报警':'较早报警');
        return <section className="ia-pair-pane" key={task+frame}>
          <div className="ia-pair-caption"><b>{name}</b>{!cross&&task===taskId&&<span>当前</span>}
            {view_changed&&<strong data-view={view_reason}>
              {view_reason==='changed'?'视角已变化':'视野待核'}
            </strong>}
            <time dateTime={observed_at}>采集 {time(observed_at,precise)}</time>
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
    {confirming?<div className="ia-pair-confirm" role="group" aria-label={joined?'恢复独立处置':'合并处置'}>
      <div>{joined?'恢复后，两条报警将分别办理。':<>
        保留较早接警的任务{items.length===2&&<>（{cross&&(items[0].task===taskId?'当前报警，':'其他机位报警，')}
          <time dateTime={items[0].observed_at}>{time(items[0].observed_at,precise)} 采集</time>）</>}，仅派单一次。两条报警记录均保留。
      </>}</div>
      <div className="ia-actions">
        <button type="button" disabled={saving} onClick={()=>ask(null)}>取消</button>
        <button type="button" className="ia-primary" disabled={blocked} onClick={change}>{joined?'确认恢复':'确认合并'}</button>
      </div>
    </div>:data&&<div className="ia-pair-tools">
      {cross&&!data.decision&&<b className="ia-pair-pending">待核</b>}
      {data.decision&&<b>{label[data.decision]}{data.decided_at&&' · '+time(data.decided_at)}</b>}
      {data.decision==='same'&&<b>{joined?'已合并处置':'分开处置'}</b>}
      {changeable&&!retry&&(dirty?<span>请先保存草稿</span>:
        <button className={joined?'':'ia-primary'} type="button" disabled={blocked} onClick={change}>{joined?'恢复独立处置':'合并处置'}</button>)}
      {!joined&&data.can_edit&&!retry&&(data.decision?
        <button type="button" disabled={locked||saving} onClick={()=>mark('undo')}>撤销标记</button>:
        data.items.length>0&&Object.entries(label).map(([value,text])=>
          <button key={value} type="button" disabled={!ready||locked||saving} onClick={()=>mark(value)}>{text}</button>))}
      {(!data.items.length&&!error)&&<button type="button" disabled={locked||saving} onClick={()=>request()}>刷新对比</button>}
      <span role="status">{saving?'正在保存…':status}</span>
      <button className="ia-pair-open" type="button" disabled={locked||saving}
        onClick={()=>{dialog.current.close();open(pair.peer);}}>{cross?'查看其他机位报警':'查看另一次报警'}</button>
    </div>}
  </>;
}

export function DispatchGroup({task,group,requestJSON,requestFile,base,dirty,dispatchChanged,locked,open,deny,Photo}){
  const [restore,start]=useState(false);
  if(!group||!uuid.test(group.primary)||!uuid.test(group.secondary)||group.primary===group.secondary||
     !['primary','secondary'].includes(group.role)||group[group.role]!==task.id)return null;
  const primary=group.role==='primary';
  const peer=primary?group.secondary:group.primary;
  const pair={peer,direction:primary?'next':'previous',restoreOnly:true,cross_camera:group.cross_camera,seconds:group.seconds};
  return <section className="ia-dispatch-group" data-role={group.role}>
    <div><b>已合并处置</b><span>{primary?'当前为主任务':'随主任务办理'}</span></div>
    <div className="ia-actions">
      <button type="button" className={primary?'':'ia-primary'} disabled={locked} onClick={()=>open(peer)}>
        {primary?'查看合并的报警':'查看主任务'}
      </button>
      {group.can_split&&(dirty?<small>请先保存草稿</small>:
        <button type="button" disabled={locked} aria-haspopup="dialog" onClick={()=>start(true)}>恢复独立处置</button>)}
    </div>
    {restore&&<Compare key={peer} pair={pair} taskId={task.id} subject={task.subject}
      {...{base,requestJSON,requestFile,locked,open,deny,dirty,dispatchChanged,Photo}}
      update={()=>{}} close={()=>start(false)}/>}
  </section>;
}

export default function IndustryCameraPair({incident,taskId,base,locked,finished,...props}){
  const [peer,select]=useState(null);
  const [confirmed,remember]=useState({});
  const pairs=incident.evidence.camera_pairs;
  if(!Array.isArray(pairs)||!uuid.test(taskId)||!base.endsWith('/tasks/'+taskId))return null;
  const options=pairs.filter(pair=>uuid.test(pair?.peer)&&pair.peer!==taskId&&
    (pair.cross_camera===undefined||typeof pair.cross_camera==='boolean')&&
    (pair.capture_reversed===undefined||typeof pair.capture_reversed==='boolean')&&
    !(pair.cross_camera&&pair.capture_reversed)&&
    ['previous','next'].includes(pair.direction)&&Number.isInteger(pair.seconds)&&pair.seconds>=0&&validDecision(pair.decision));
  const local=options.filter(pair=>!pair.cross_camera);
  const other=options.filter(pair=>pair.cross_camera);
  const current=options.find(item=>item.peer===peer);
  const adjacent=current&&!current.cross_camera&&local.length===2&&local[0].direction!==local[1].direction
    ? [...local].sort((a,b)=>Number(a.direction==='next')-Number(b.direction==='next')):null;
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
        pair.capture_reversed?(pair.direction==='previous'?'对比先接警画面':'对比后接警画面'):
        pair.direction==='previous'?'对比上次报警':'对比下次报警'}
      <span>{pair.cross_camera?(decision||'待核')+' · '+gap(pair.seconds):
        decision||(pair.capture_reversed?'较早画面后到':gap(pair.seconds,pair.camera_gap_ms))}</span>
    </button>;
  }
  return <div className="ia-pair-links">
    {local.map(launch)}
    {other.map(launch)}
    {current&&<Compare key={base} {...props} {...{taskId,base,locked,adjacent}} choose={select}
      pair={current} update={update} close={()=>select(null)}/>}
  </div>;
}
