import React,{useEffect,useRef,useState} from 'react';
import './industry-dispatch.css';

const labels={requested:'等待批准',reserved:'已安排',declined:'未批准',withdrawn:'已撤回',released:'已归还'};
const actions={approve:'批准调整',decline:'退回申请',withdraw:'撤回申请',release:'登记归还',ack:'我已知晓'};
const confirm={approve:'确认调整并通知',decline:'确认退回',withdraw:'确认撤回',release:'确认已归还'};
const update='industry-dispatch-change';
const post=body=>({method:'POST',body:JSON.stringify(body)});
const period=item=>item.start_at.replace('T',' ')+' 至 '+
  (item.start_at.slice(0,10)===item.end_at.slice(0,10)?item.end_at.slice(11):item.end_at.replace('T',' '));
const message=e=>typeof e?.detail==='string'?e.detail:'暂时无法核对资源安排，请重试。';

export function DispatchInbox({base,requestJSON,locked,open}){
  const [items,set]=useState([]),[failed,fail]=useState(false),[tick,retry]=useState(0);
  useEffect(()=>{
    let active=true,busy=false;
    async function refresh(){
      if(busy||document.hidden)return;
      busy=true;
      try{
        const notices=await requestJSON(base+'/dispatch-inbox',{cache:'no-store'});
        if(!Array.isArray(notices))throw Error();
        if(active){set(notices);fail(false);}
      }catch{if(active){set([]);fail(true);}}
      finally{busy=false;}
    }
    refresh();
    const timer=setInterval(refresh,30000);
    window.addEventListener(update,refresh);
    window.addEventListener('focus',refresh);
    return ()=>{active=false;clearInterval(timer);window.removeEventListener(update,refresh);window.removeEventListener('focus',refresh);};
  },[base,requestJSON,tick]);
  if(failed)return <div className="ia-resource-notices">调度通知未更新 <button onClick={()=>retry(v=>v+1)}>重试</button></div>;
  if(!items.length)return null;
  return <div className="ia-resource-notices" aria-label="调度通知">
    <b>调度通知</b>{items.map(item=><button key={item.id+':'+item.task_id} disabled={locked} onClick={()=>open(item.task_id)}>
      {item.equipment_id} · {item.state==='requested'?'待我审批':item.state==='reserved'?'应急调整':labels[item.state]}　{item.title} ›
    </button>)}
  </div>;
}

function DispatchForm({task,base,requestJSON,locked,open}){
  const [data,set]=useState(null),[expanded,expand]=useState(false),[busy,working]=useState(false);
  const [start,since]=useState(''),[end,until]=useState(''),[crew,person]=useState(''),[reason,purpose]=useState('');
  const [choice,pick]=useState(''),[valid,checked]=useState(false),[error,fail]=useState('');
  const [confirmation,ask]=useState(null),[notice,say]=useState(''),[retry,hold]=useState(null);
  const current=useRef(0),writing=useRef(false);
  async function refresh(filter=null){
    const n=++current.current;
    working(true);fail('');ask(null);
    try{
      const result=filter?
        await requestJSON(base+'/dispatch/check',post(filter)):
        await requestJSON(base+'/dispatch',{cache:'no-store'});
      if(current.current!==n)return;
      if(!Array.isArray(result?.records))throw Error();
      set(result);
      if(result.can_request){
        since(result.start_at);until(result.end_at);
        if(!filter)person('');
        checked(!!filter);
      }
      pick('');
    }catch(e){
      if(current.current===n){
        checked(false);fail(message(e));
        if([401,403,404].includes(e.status))set(null);
      }
    }finally{if(current.current===n)working(false);}
  }
  useEffect(()=>{
    refresh();
    return ()=>{current.current++;};
  },[base,task.version]);
  async function send(command){
    if(writing.current||locked)return;
    writing.current=true;working(true);fail('');say('');ask(null);
    const n=++current.current;
    try{
      const result=await requestJSON(base+'/dispatch',post(command));
      if(!result?.saved)throw Error();
      if(n!==current.current)return;
      say({reserve:'已安排人员和机具',request:'已提交调整申请',approve:'已调整并通知原工单负责人',
          decline:'申请已退回',release:'已登记归还',withdraw:'申请已撤回',ack:'已确认通知'}[command.action]);
      hold(null);purpose('');set(null);expand(false);
      window.dispatchEvent(new window.Event(update));
      await refresh();
    }catch(e){
      if(n===current.current){
        fail(message(e));checked(false);
        if(![400,401,403,404,409,422].includes(e.status))hold(command);
        else hold(null);
        if([401,403,404].includes(e.status))set(null);
      }
    }finally{
      writing.current=false;
      if(current.current===n)working(false);
    }
  }
  function act(record,action){
    const command={action,dispatch_id:record.id,request_id:crypto.randomUUID(),expected_state:record.state};
    if(action==='ack')send(command);
    else ask(command);
  }
  function edit(setter){
    return event=>{setter(event.target.value);checked(false);pick('');};
  }
  if(!error&&!data?.can_request&&!data?.records?.length)return null;
  const selected=valid&&data?.choices?.find(v=>v.equipment_id===choice);
  const disabled=busy||locked||!!retry;
  return <section className="ia-card ia-resource" aria-label="机具与人员">
    <div className="ia-bar"><b>机具与人员</b>
      {data?.can_request&&!expanded&&<button disabled={disabled} onClick={()=>expand(true)}>协调机具与人员</button>}
      {expanded&&<button disabled={disabled} onClick={()=>expand(false)}>收起</button>}
    </div>
    {notice&&<p role="status">{notice}</p>}
    {busy&&<small role="status">正在核对安排…</small>}
    {error&&<div role="alert">{error} <button disabled={busy||locked} onClick={()=>retry?send(retry):refresh()}>
      {retry?'核对原请求':'刷新安排'}</button></div>}
    {data?.records.map(item=><div className="ia-resource-slot" key={item.id}>
      <strong>{item.equipment_id} · {item.crew}</strong>　<b>{labels[item.state]}</b>
      <small>{period(item)}</small>
      <p>{item.reason}</p>
      {item.affected_here&&<button disabled={disabled} onClick={()=>open(item.task_id)}>应急任务 · {item.title} ›</button>}
      {!item.affected_here&&item.affected.map(r=><button disabled={disabled} key={r.task_id} onClick={()=>open(r.task_id)}>原工单 · {r.title} ›</button>)}
      {item.can_withdraw&&!item.affected_here&&<small>{data.has_approver===false?
        '暂无其他管理员审批。可撤回申请，改选空闲机具、人员或时段。':'等待另一名管理员审批。'}</small>}
      {item.state==='reserved'&&item.affected.length>0&&<small>应急期间暂停原工单的重叠安排，归还后恢复。</small>}
      <div className="ia-actions">
        {Object.keys(actions).filter(a=>item['can_'+a]&&(!item.affected_here||a==='ack')&&
          !(a==='decline'&&item.can_withdraw)).map(a=>
          <button key={a} disabled={disabled} onClick={()=>act(item,a)}>{actions[a]}</button>)}
      </div>
      {confirmation?.dispatch_id===item.id&&<div className="ia-resource-confirm">
        {confirmation.action==='approve'&&<p>确认后将临时调整上述工单，并通知原负责人。</p>}
        <button disabled={disabled} onClick={()=>ask(null)}>取消</button>
        <button className="ia-primary" disabled={disabled} onClick={()=>send(confirmation)}>{confirm[confirmation.action]}</button>
      </div>}
    </div>)}
    {data?.can_request&&expanded&&<fieldset disabled={disabled}>
      <label>开始时间<input type="datetime-local" value={start} onChange={edit(since)}/></label>
      <label>结束时间<input type="datetime-local" value={end} onChange={edit(until)}/></label>
      <label>人员或班组<input value={crew} maxLength={100} onChange={edit(person)} placeholder="使用工单上的姓名或班组全称"/></label>
      <button disabled={!start||!end||!crew.trim()} onClick={()=>refresh({start,end,crew:crew.trim()})}>查看可用安排</button>
      {valid&&data.choices.length===0&&<small>暂无机具记录。请先在机械库核对可用情况。</small>}
      {valid&&data.choices.map(item=><div className="ia-resource-slot" key={item.equipment_id}>
        <button disabled={!!item.blocked} aria-pressed={choice===item.equipment_id}
          onClick={()=>pick(item.equipment_id)}>{item.equipment_id} · {item.blocked||(item.conflicts.length?'需协调':'可安排')}</button>
        <small>{[item.store,item.capability].filter(Boolean).join(' · ')}</small>
        {item.conflicts.map((c,i)=>c.task_id?<button className="ia-clash" key={i} onClick={()=>open(c.task_id)}>
          {c.title} · {c.crew}　{period(c)} ›</button>:<small key={i}>{c.title}</small>)}
      </div>)}
      {valid&&data.choices.some(i=>i.blocked||i.conflicts.length>0)&&<small>可改选空闲机具、人员或时段。已出库的机具需先归还。</small>}
      {selected&&<>
        {selected.conflicts.length>0&&<small role="status">{data.has_approver===false?
          '暂无其他管理员审批。可改选空闲安排，或提交后等待管理员到位。':'调整须由另一名管理员审批。'}</small>}
        <label>调度原因<textarea value={reason} maxLength={300} rows={2} onChange={e=>purpose(e.target.value)}/></label>
        <button className="ia-primary" disabled={!reason.trim()} onClick={()=>send({action:selected.conflicts.length?'request':'reserve',
          equipment_id:selected.equipment_id,crew:crew.trim(),start_at:start,end_at:end,plan:selected.plan,
          reason:reason.trim(),request_id:crypto.randomUUID()})}>
          {selected.conflicts.length?'提交调整申请':'确认安排'}</button>
      </>}
    </fieldset>}
  </section>;
}

export default function IndustryDispatch(props){
  return <DispatchForm key={props.base} {...props}/>;
}
