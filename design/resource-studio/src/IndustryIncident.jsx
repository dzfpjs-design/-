import React,{useEffect,useRef,useState} from 'react';
import './industry-incident.css';

const displayTime=value=>value?new Date(value).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
}):'';
const sourceLabels={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像',field:'现场核查'};
const verdictLabels={alarm:'发现异常',clear:'未见异常',unknown:'无法核实'};
const pad=value=>String(value).padStart(2,'0');

export function AckStatus({alert}){
  const [now,setClock]=useState(Date.now);
  const until=alert?.waiting&&!alert.escalated?Date.parse(alert.deadline_at):NaN;
  useEffect(()=>{
    if(!Number.isFinite(until)||until<=Date.now())return;
    const timer=window.setInterval(()=>{
      const time=Date.now();
      setClock(time);
      if(time>=until)window.clearInterval(timer);
    },1000);
    return ()=>window.clearInterval(timer);
  },[until]);
  if(!alert)return null;
  if(!alert.waiting)return alert.acknowledged_at&&alert.stage!=='archived'
    ?<span className="ia-ack-done">{alert.role} · 已签收 {displayTime(alert.acknowledged_at)}</span>:null;
  const seconds=Math.ceil((until-now)/1000);
  const label=alert.escalated?'已升级至'+(alert.escalated_to||'工作区管理员'):
    seconds<=0?'签收超时':Number.isFinite(seconds)?'待签收 '+pad(Math.floor(seconds/60))+':'+pad(seconds%60):'待签收';
  return <span className="ia-ack">{alert.role&&alert.role+' · '}{label}</span>;
}

export function IncidentBell({path,requestJSON,currentId,version,locked,open,quiet,deny}){
  const [feed,setFeed]=useState(null),[failed,fail]=useState(false);
  const [expanded,expand]=useState(false),[reload,retry]=useState(0);
  const previous=useRef(new Set()),root=useRef(null);
  useEffect(()=>{
    const control=new AbortController();
    let timer,loading=false;
    async function poll(){
      if(control.signal.aborted||loading)return;
      window.clearTimeout(timer);
      loading=true;
      try{
        const data=await requestJSON(path+'/alerts',{cache:'no-store',signal:control.signal});
        if(control.signal.aborted)return;
        if(!Array.isArray(data?.items)||!Number.isInteger(data.total))throw Error();
        const keys=data.items.map(item=>[item.id,item.alert.stage,item.alert.escalated].join(':'));
        if(!quiet&&keys.some(key=>!previous.current.has(key)))expand(true);
        if(!data.items.length)expand(false);
        previous.current=new Set(keys);
        setFeed(data);fail(false);
      }catch(e){
        if(control.signal.aborted)return;
        if([401,403].includes(e.status)){deny();return;}
        fail(true);
      }finally{
        loading=false;
        if(!control.signal.aborted)timer=window.setTimeout(poll,10000);
      }
    }
    const focus=()=>{if(document.visibilityState!=='hidden')poll();};
    poll();
    window.addEventListener('focus',focus);
    document.addEventListener('visibilitychange',focus);
    return ()=>{
      control.abort();window.clearTimeout(timer);
      window.removeEventListener('focus',focus);
      document.removeEventListener('visibilitychange',focus);
    };
  },[path,currentId,version,quiet,reload,requestJSON,deny]);
  useEffect(()=>{
    if(!expanded)return;
    const outside=e=>{if(!root.current?.contains(e.target))expand(false);};
    const escape=e=>{if(e.key==='Escape')expand(false);};
    document.addEventListener('pointerdown',outside);
    document.addEventListener('keydown',escape);
    return ()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape);};
  },[expanded]);
  if(!feed?.total&&!failed)return null;
  const escalated=feed?.items.some(item=>item.alert.escalated);
  return <div ref={root} className="ia-alerts">
    <button type="button" className="ia-alert-toggle" aria-expanded={expanded} aria-live="polite"
      onClick={()=>expand(!expanded)}>
      {feed?.total?(escalated?'已升级 · ':'紧急 · ')+'待签收 '+feed.total: '告警更新失败'}{failed&&feed?.total?' · 待刷新':''}
    </button>
    {expanded&&<section className="ia-inbox" aria-label="紧急告警">
      <div className="ia-bar">
        <b>紧急告警</b>
        <button type="button" aria-label="收起紧急告警" onClick={()=>expand(false)}>×</button>
      </div>
      {failed&&<div role="alert">暂时未能更新告警<button type="button" onClick={()=>retry(v=>v+1)}>重试</button></div>}
      {feed?.items.map(item=><button key={item.id} className="ia-alert-item" disabled={locked}
        onClick={()=>{expand(false);if(currentId!==item.id)open(item.id);}}>
        <b>{item.title}</b>
        <small>{item.current_step_name} · {item.can_handle?'待我签收':item.subject}</small>
        <AckStatus alert={item.alert}/>
      </button>)}
      {feed?.items.length<feed?.total&&<small>更多待签收事项请查看任务清单</small>}
    </section>}
  </div>;
}

// Only update event metadata. Never let a poll replace a draft, its signed
// evidence, or the step/version used by an in-flight action.
export function useIncident({task,base,requestJSON,locked,deny,recheck}){
  const [snapshot,setSnapshot]=useState(task);
  const [stale,flag]=useState(false),[error,warn]=useState('');
  const [revision,refresh]=useState(0),[busy,wait]=useState(false);
  const [checked,check]=useState(null),[updated,markUpdated]=useState(false);
  useEffect(()=>{
    setSnapshot(task);check(null);flag(false);warn('');
  },[task]);
  const active=!!(task.alert||task.incident_evidence||task.aircraft_review)&&task.status!=='completed';
  const wanted=useRef(false),confirmed=useRef(recheck);
  useEffect(()=>{
    if(!active||locked)return;
    const control=new AbortController();
    let timer;
    const explicit=wanted.current;
    if(confirmed.current!==recheck){
      confirmed.current=recheck;
      flag(true);check(null);markUpdated(true);
    }
    async function update(allowChanges){
      try{
        const fresh=await requestJSON(base,{signal:control.signal,cache:'no-store'});
        if(control.signal.aborted)return;
        if(fresh?.id!==task.id||fresh.version!==task.version||fresh.current_step_id!==task.current_step_id){
          warn('办理进度已变化，请刷新任务。');
          return;
        }
        warn('');
        const changed=fresh.incident_evidence?.token!==snapshot.incident_evidence?.token;
        const deciding=(task.coordination?.stage==='decide'||(task.coordination?.stage==='field'&&snapshot.incident_evidence?.fire))&&task.can_handle&&task.status==='in_progress';
        const canUpdate=allowChanges||!changed||!deciding;
        setSnapshot(previous=>({...previous,alert:fresh.alert,aircraft_review:fresh.aircraft_review,
          ...(canUpdate?{incident_evidence:fresh.incident_evidence,coordination:fresh.coordination}:{})}));
        if(changed&&deciding)markUpdated(true);
        if(allowChanges){
          flag(false);check(null);
        }else if(!canUpdate){
          flag(true);check(null);
        }
      }catch(e){
        if(control.signal.aborted)return;
        if([401,403,404].includes(e.status)){deny();return;}
        warn('未能更新核查进度');
      }finally{
        if(!control.signal.aborted){
          wanted.current=false;
          wait(false);
          timer=window.setTimeout(()=>update(false),10000);
        }
      }
    }
    if(explicit)update(true);
    else timer=window.setTimeout(()=>update(false),10000);
    return ()=>{control.abort();window.clearTimeout(timer);};
  },[task,active,locked,requestJSON,base,recheck,revision,deny,snapshot.incident_evidence?.token]);
  const reload=()=>{wanted.current=true;wait(true);refresh(v=>v+1);};
  const evidence=snapshot.incident_evidence;
  const reviewing=task.coordination?.stage==='field'&&!!evidence?.fire;
  const deciding=task.coordination?.stage==='decide'||reviewing;
  const needsReview=deciding&&task.status==='in_progress'&&task.can_handle&&!!evidence&&
    (updated||(reviewing?evidence.fire.revised:evidence.conflict||evidence.changed));
  const reviewed=!!evidence?.token&&checked===evidence.token;
  return {alert:snapshot.alert,coordination:snapshot.coordination,aircraft:snapshot.aircraft_review,evidence,needsReview,reviewed,
    confirm:value=>check(value?evidence.token:null),stale,reload,busy,error,
    block:deciding&&(stale||needsReview&&!reviewed||busy||(!reviewing&&snapshot.aircraft_review?.pending)),
    token:deciding?evidence?.token:null};
}

export function IncidentEvidence({incident,locked}){
  const {alert,evidence,stale,busy,error,reload,needsReview,reviewed,confirm}=incident;
  const reports=alert?.reports||[];
  const entries=evidence?.items||[];
  if(!entries.length&&!reports.length&&!evidence?.fusion&&!error&&!stale&&!needsReview&&!evidence?.message&&!evidence?.token)return null;
  return <section className="ia-incident-evidence" aria-label="核查依据">
    <div className="ia-bar"><b>核查依据</b>
      {alert?.stage!=='archived'&&<button disabled={busy||locked} type="button" onClick={reload}>
        {busy?'正在核对…':'刷新材料'}</button>}
    </div>
    {stale&&<p role="alert">观测已更新，请刷新材料后重新核对。</p>}
    {error&&<p role="alert">{error}</p>}
    {!stale&&!error&&evidence?.fusion&&<div className="ia-fusion">
      <strong>{evidence.fusion.title}</strong>
      {evidence.fusion.sources.length>0&&<small>异常来源　{evidence.fusion.sources.join('、')}</small>}
      {evidence.fusion.reasons.length>0&&<span>{evidence.fusion.reasons.join('。')}</span>}
    </div>}
    {!stale&&!error&&!entries.length&&!reports.length&&!evidence?.message&&!evidence?.fusion&&<small>暂无可核对的观测</small>}
    {!stale&&evidence?.message&&<p className={evidence.conflict||evidence.changed?'ia-incident-conflict':''}>{evidence.message}</p>}
    {!stale&&evidence?.conflict&&!evidence.message&&<p className="ia-incident-conflict">观测结果有分歧，需核对原始记录。</p>}
    {reports.length>0&&<details open={reports.length===1}>
      <summary>人工上报 · {reports.length} 条</summary>
      {reports.map((entry,i)=><div className="ia-report" key={i}>
        <b>{entry.title}</b><time>{displayTime(entry.at)}</time>
        {entry.note&&<p>{entry.note}</p>}
      </div>)}
    </details>}
    {entries.length>0&&<details open={entries.length<=3||needsReview}>
      <summary>多源观测 · {evidence.total??entries.length} 条</summary>
      <div className="ia-observations">
        {entries.map((entry,i)=><div className="ia-report" key={i}>
          <b>{sourceLabels[entry.source]||entry.source}</b>
          <time>{displayTime(entry.observed_at)}</time>
          <span>{entry.summary}</span>
          <small>{[entry.use||verdictLabels[entry.verdict],entry.mode,entry.daily&&'已纳入每日汇总',entry.triggered&&'关联告警',entry.received&&'已接收'].filter(Boolean).join(' · ')}</small>
        </div>)}
      </div>
    </details>}
    {needsReview&&<label className="ia-inline ia-option">
      <input type="checkbox" checked={reviewed} disabled={stale||busy||locked} onChange={e=>confirm(e.target.checked)}/>
      已核对{evidence.conflict?'有分歧的观测':'最新材料'}
    </label>}
  </section>;
}

export function IncidentTrail({alert}){
  if(!alert?.timeline?.length)return null;
  return <details className="ia-incident-trail">
    <summary>响应记录</summary>
    {alert.timeline.map((item,i)=><div key={i}>
      <span>{item.label}{item.role&&' · '+item.role}</span><time dateTime={item.at}>{displayTime(item.at)}</time>
    </div>)}
  </details>;
}
