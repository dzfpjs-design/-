import React, {useState,useEffect} from 'react';
import './industry-camera.css';

const sources={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像',field:'现场核查',other:'其他来源'};
const conclusions={alarm:'发现异常',clear:'未见异常',unknown:'无法核实'};
export function Findings({values}){
  const entries=Object.entries(values||{});
  return entries.length?<small className="ia-findings">{entries.map(([key,v])=>sources[key]+' · '+conclusions[v]).join('　')}</small>:null;
}

export function FindingEditor({coord,draft,patch}){
  if(!['observe','field'].includes(coord?.stage))return null;
  const field=coord.stage==='field';
  const choose=(key,value)=>{
    const findings={...draft.findings};
    if(value)findings[key]=value;else delete findings[key];
    patch({findings});
  };
  return <div className="ia-finding-editor">
    <small>{field?'现场反馈':'观测结果'}</small>
    <div>{(field?['field']:['camera','sensor','satellite']).map(k=><label key={k}>{sources[k]}
      <select aria-label={sources[k]+'结果'} value={draft.findings?.[k]||''} onChange={e=>choose(k,e.target.value)}>
        <option value="">请选择</option>
        {Object.entries(conclusions).map(([value,text])=><option key={value} value={value}>{text}</option>)}
      </select>
    </label>)}</div>
    {!field&&<button type="button" onClick={()=>patch({findings:{camera:'unknown',sensor:'unknown',satellite:'unknown'}})}>均无法核实</button>}
  </div>;
}

export function readyToSubmit(coord,draft){
  if(!coord)return true;
  if(coord.stage==='dispatch'&&coord.flight&&coord.flight.status!=='ended')return false;
  return !['observe','field'].includes(coord.stage)||!!Object.keys(draft.findings||{}).length;
}

const operations={plan:'规划航线',start:'确认起飞',return:'返航',finish:'结束任务'};

const coverageLabels={inside:'预计可见',outside:'视野外',blocked:'有遮挡',unknown:'视野待核'};

function Supplement({advice}){
  if(!advice)return null;
  return <section className="ia-supplement" aria-label="补充核查建议">
    <strong>{advice.title}</strong><p>{advice.reason}</p>
    {advice.evidence.map((item,i)=><div key={i}>
      <span>{item.name&&<b>{item.name}　</b>}
        {item.origin&&<span className="ia-sight-tag">报警来源</span>}
        {Object.hasOwn(coverageLabels,item.coverage)&&
          <span className="ia-sight-tag" data-coverage={item.coverage}>{coverageLabels[item.coverage]}</span>}
        {item.coverage?<span className="ia-sight-value">{item.text}</span>:item.text}
        {item.basis&&<small>{item.basis}</small>}
      </span>
      <time dateTime={item.at}>{new Date(item.at).toLocaleTimeString('zh-CN',{
        timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false
      })}</time>
    </div>)}
  </section>;
}

function FlightPath({route}){
  if(!route?.outbound)return null;
  return <section aria-label="往返航线" className="ia-route">
    <div><b>去程　</b>{route.outbound.join(' → ')}</div>
    <div><b>返程　</b>{route.inbound.join(' → ')}</div>
    <div>距现场 {route.offset_m} 米 · 往返 {route.distance_m} 米 · 共 {route.duration_seconds} 秒（含观察 {route.observation_seconds} 秒）</div>
    {route.reserve_seconds!=null&&<small>扣除预留的 {route.reserve_seconds} 秒后，续航富余 {route.margin_seconds} 秒</small>}
  </section>;
}

function Aircraft({task,base,requestJSON,run,dirty,locked,hold}){
  const [reading,show]=useState(null),[failed,fail]=useState(false),[attempt,retry]=useState(0);
  useEffect(()=>{
    let active=true;
    fail(false);show(null);
    requestJSON(base+'/aircraft',{cache:'no-store'}).then(data=>{
      if(!active)return;
      if(!data||typeof data.available!=='boolean'||!Array.isArray(data.actions)||
        ((data.available||data.supplement)&&data.version!==task.version))throw Error();
      show(data);
      hold(!!(data.can_continue_field||data.supplement?.choice==='pending'||
        data.available&&data.status!=='ended'&&data.plan));
    }).catch(()=>{if(active)fail(true);});
    return ()=>{active=false;};
  },[base,task.version,attempt,hold]);
  useEffect(()=>{
    if(!reading?.supplement&&!reading?.route)return;
    const refresh=()=>{show(null);retry(x=>x+1);};
    const interval=reading.route&&reading.can_continue_field?10:30;
    const timer=setTimeout(refresh,1000*Math.min(interval,Math.max(1,reading.refresh_seconds||interval)));
    window.addEventListener('focus',refresh);
    return ()=>{
      clearTimeout(timer);
      window.removeEventListener('focus',refresh);
    };
  },[reading]);
  if(failed)return <div className="ia-flight">无法核对观测和设备　<button disabled={locked} onClick={()=>retry(x=>x+1)}>重试</button></div>;
  if(!reading)return <small role="status">正在核对观测和设备…</small>;
  if(!reading.available)return reading.supplement?<div>
    <Supplement advice={reading.supplement}/>
    <button type="button" disabled={locked} onClick={()=>retry(x=>x+1)}>重新核对</button>
  </div>:<small>{reading.can_continue_field?'飞行回执待核对':'暂无可用无人机'}</small>;
  const {device_name,message,plan,actions,observation,route,route_token}=reading;
  return <div className="ia-flight">
    <Supplement advice={reading.supplement}/>
    <b>{device_name}</b>
    {route?.measured_at&&<small>　电量 {route.battery_pct}% · {new Date(route.measured_at).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})} 更新</small>}
    {route?.alert?<p className="ia-warn" role="alert">{message}</p>:<p>{message}</p>}
    <FlightPath route={route}/>
    {plan&&!route&&<small>距现场 {plan.distance_m} 米 · 观察 {plan.observation_seconds} 秒 · 预计往返 {plan.duration_seconds} 秒</small>}
    {observation&&<p>{observation}</p>}
    {dirty&&actions.length>0&&<small>请先保存草稿</small>}
    <fieldset className="ia-actions" disabled={dirty||locked}>
      {actions.filter(action=>Object.hasOwn(operations,action)).map(action=>
        <button key={action} type="button" onClick={()=>run(action,['plan','start'].includes(action)?route_token:undefined)}>{operations[action]}</button>)}
      <button type="button" onClick={()=>retry(x=>x+1)}>更新状态</button>
    </fieldset>
  </div>;
}

export function AircraftReview({receipt,base,requestJSON,locked,deny,reload}){
  const [checking,setChecking]=useState(false),[error,setError]=useState('');
  const controller=React.useRef(null);
  useEffect(()=>()=>controller.current?.abort(),[]);
  if(!receipt)return null;
  async function verify(){
    if(controller.current)return;
    const c=new AbortController();
    controller.current=c;
    setChecking(true);setError('');
    try{
      const result=await requestJSON(base+'/aircraft/reconcile',{method:'POST',body:'{}',signal:c.signal});
      if(c.signal.aborted)return;
      if(result?.pending!==false)throw Error();
      reload();
    }catch(e){
      if(c.signal.aborted)return;
      if([401,403].includes(e.status))return deny();
      setError(typeof e.detail==='string'?e.detail:'暂时无法核对设备回执，请重试。');
    }finally{
      controller.current=null;
      if(!c.signal.aborted)setChecking(false);
    }
  }
  return <section className={receipt.pending?'ia-warn':'ia-receipt-ok'} aria-label="设备回执">
    {receipt.message}
    {receipt.pending&&receipt.can_reconcile&&<button type="button" disabled={locked||checking}
      onClick={verify}>{checking?'正在核对…':'核对设备回执'}</button>}
    {error&&receipt.pending&&<small role="alert">{error}</small>}
  </section>;
}

export function Coordination({task,locked,dirty,run,patch,draft,base,requestJSON,hold}){
  const c=task.coordination;
  if(!c||c.stage==='intake')return null;
  const actor=!task.automation&&task.can_handle&&task.status==='in_progress';
  const scheduling=c.stage==='dispatch';
  const adopt=()=>{
    if(!draft.note)patch({note:c.suggestion});
    else patch({note:draft.note+'\n'+c.suggestion});
  };
  return <aside className="ia-card ia-coordination">
    <div className="ia-bar"><h3>{scheduling?'核查安排':c.advice?'综合研判':'多源核查'}</h3></div>
    {!scheduling&&<p>{c.inventory}</p>}
    {c.advice&&<p className="ia-route">{c.advice}</p>}
    {actor&&c.suggestion&&!draft.note.includes(c.suggestion)&&<button disabled={locked||draft.note.length+c.suggestion.length+1>5000}
      onClick={adopt}>{draft.note?'追加至草稿':'填入草稿'}</button>}
    {scheduling&&actor&&<Aircraft {...{task,base,requestJSON,run,dirty,locked,hold}}/>}
  </aside>;
}
