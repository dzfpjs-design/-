import React,{useEffect,useRef,useState} from 'react';
import './industry-improvement.css';

const agents={business:'业务智能体',perception:'多模感知智能体',data:'数据管理智能体'};
const examples={business:'提醒经办人先补齐曾被退回的材料',perception:'遇到逆光时增加其他角度的核查',data:'合并同名地块前先核对界桩和所属林班'};
const states={pending:'待复核',active:'试用中',paused:'已暂停',expired:'已到期',rolled_back:'已回退',
  rejected:'已退回',superseded:'依据已变化'};
const actions={propose:'提出建议',evaluate:'对照复核',approve:'批准试用',reject:'退回',
  pause:'暂停试用',resume:'继续试用',rollback:'回退'};
const confirm={propose:'提交建议',evaluate:'保存对照',approve:'确认批准',reject:'确认退回',
  pause:'确认暂停',resume:'确认继续',rollback:'确认回退'};
const result={better:'有改善',worse:'有指标变差',unchanged:'无变化'};
const metrics=[['minutes','复核分钟',525600],['seconds','响应秒数',31536000],['cost','单件成本（元）',10000000]];
const columns=[['baseline','原方式'],['candidate','改进后']];
const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
const stamp=value=>value?clock.format(new Date(value)):'';
const outcome=row=>row.miss?'漏检':row.false_alarm?'误报':'无误报或漏检';
const recordText=row=>outcome(row)+' · 复核 '+row.minutes+' 分钟 · 响应 '+row.seconds+' 秒 · 成本 '+row.cost+' 元';
const current=item=>['pending','active','paused'].includes(item.state);

function Evidence({row}){
  return row&&<div className="ii-evidence"><strong>{row.business} · {row.subject}</strong>
    <small>{row.title} · {stamp(row.at)}</small><p>{row.evidence}</p></div>;
}

function History({item,expanded=false}){
  if(!item.checks.length&&!item.decisions?.length)return null;
  return <details className="ii-history" open={expanded}><summary>对照与审核记录 · {item.checks.length+(item.decisions?.length||0)}</summary>
    {item.checks.map(c=><div key={c.task_id}>
      <strong>{c.phase==='trial'?'试用跟踪':'独立对照'} · {result[c.result]}</strong>
      <small>{c.title} · {stamp(c.at)}</small>
      <p>原方式　{recordText(c.baseline)}</p>
      <p>改进后　{recordText(c.candidate)}</p>
      <p>{c.reason}</p>
    </div>)}
    {item.decisions?.map((d,i)=><div key={i}><strong>{actions[d.action]} · {stamp(d.at)}</strong><p>{d.reason}</p></div>)}
  </details>;
}

function Summary({item}){
  return <>
    <div className="ii-title"><b>{item.business} · {agents[item.agent]}</b>
      <span className={'ii-status '+item.state}>{states[item.state]}</span></div>
    <p className="ii-reminder">{item.advice}</p><small>依据　{item.reason}</small>
    <small>试用范围　{item.trial_subject}{item.until?' · 已用 '+item.count+' / 5 件 · 至 '+stamp(item.until):''}</small>
  </>;
}

function Row({item,show,begin}){
  return <article className="ii-item">
    <Summary item={item}/>
    <History item={item}/>
    <p className="ii-notice">{item.notice}</p>
    <div className="ii-actions"><button onClick={()=>show(item.task_id)}>查看原单</button>
      {item.actions.map(action=><button key={action}
        className={['evaluate','approve','resume'].includes(action)?'ia-primary':''}
        onClick={()=>begin(action,item)}>{actions[action]}</button>)}
    </div>
  </article>;
}

function Comparison({form,patch}){
  const cell=(key,name,limit)=>columns.map(([id,label])=>{
    const props={'aria-label':label+name,required:true,value:form[id][key]??'',
      onChange:e=>patch({[id]:{...form[id],[key]:e.target.value}})};
    return key==='outcome'?<select key={id} {...props}>
      <option value="">请选择</option><option value="normal">无误报或漏检</option>
      <option value="miss">漏检</option><option value="false_alarm">误报</option>
    </select>:<input key={id} type="number" min="0" max={limit} step={key==='seconds'?1:'any'} {...props}/>;
  });
  return <>
    <div className="ii-compare">
      <strong>人工对照</strong><b>原方式</b><b>改进后</b>
      <span>核实结果</span>{cell('outcome','核实结果')}
      {metrics.map(([key,label,max])=><React.Fragment key={key}><span>{label}</span>{cell(key,label,max)}</React.Fragment>)}
    </div>
    <small>{form.item.state==='pending'?'各项均不变差且至少一项改善，才可申请试用。':'任一指标变差将立即回退。'}</small>
  </>;
}

function Editor({form,patch,data,submit,cancel,disabled}){
  const {action,item}=form,proposal=action==='propose',evaluate=action==='evaluate';
  const cases=data.cases.filter(c=>proposal||item.eligible.includes(c.id));
  const selected=cases.find(c=>c.id===form.task);
  const evidence=item&&data.cases.find(c=>c.id===item.task_id);
  const label=proposal?'归档任务':'对照任务';
  return <form onSubmit={e=>{e.preventDefault();submit(selected);}}>
    <fieldset disabled={disabled}>
      {item&&<><Summary item={item}/>{!evaluate&&<><Evidence row={evidence}/><History item={item} expanded/></>}</>}
      {(proposal||evaluate)&&<>
        <label>{label}<select aria-label={label} required value={form.task} onChange={e=>{
          const row=cases.find(c=>c.id===e.target.value);
          patch({task:e.target.value,agent:row?.agents[0]||'',target:row?.subject||'',baseline:{},candidate:{}});
        }}>
          <option value="">请选择任务</option>
          {cases.map(c=><option key={c.id} value={c.id}>{c.title} · {c.subject} · {stamp(c.at)}</option>)}
        </select></label>
        <Evidence row={selected}/>
      </>}
      {proposal&&selected&&<>
        <div className="ii-pair">
          <label>改进对象<select aria-label="改进对象" value={form.agent} onChange={e=>patch({agent:e.target.value})}>
            {selected.agents.map(k=><option value={k} key={k}>{agents[k]}</option>)}
          </select></label>
          <label>试用地点或对象<input aria-label="试用地点或对象" required maxLength={300}
            value={form.target} onChange={e=>patch({target:e.target.value})}/></label>
        </div>
        <label>核对提醒<textarea aria-label="核对提醒" rows={2} required maxLength={160} placeholder={examples[form.agent]}
          value={form.advice} onChange={e=>patch({advice:e.target.value})}/></label>
      </>}
      {evaluate&&selected&&<Comparison form={form} patch={patch}/>}
      {(selected||(!proposal&&!evaluate))&&<>
        <label>{proposal?'提出依据':evaluate?'对照依据':'处理意见'}
          <textarea aria-label={proposal?'提出依据':evaluate?'对照依据':'处理意见'} rows={2} required maxLength={300}
            value={form.reason} onChange={e=>patch({reason:e.target.value})}/>
        </label>
        {(proposal||action==='approve')&&<small>试用仅增加核对提醒。批准后 7 天内，最多用于指定对象的 5 件新任务。</small>}
        {action==='rollback'&&<small>后续任务将不再使用此提醒，已办理的记录保留。</small>}
      </>}
      <div className="ii-actions"><button type="button" onClick={cancel}>取消</button>
        <button type="submit" className="ia-primary" disabled={!form.reason.trim()||(proposal&&(!form.advice.trim()||!form.target.trim()))||
          ((proposal||evaluate)&&!selected)}>{confirm[action]}</button>
      </div>
    </fieldset>
  </form>;
}

function command(form,selected,data){
  const {action,item}=form;
  const body={action,request_id:crypto.randomUUID(),release:data.release,reason:form.reason.trim()};
  if(item)Object.assign(body,{id:item.id,version:item.version});
  if(selected)Object.assign(body,{task_id:selected.id,case_token:selected.token});
  if(action==='propose')Object.assign(body,{trial_subject:form.target.trim(),agent:form.agent,advice:form.advice.trim()});
  if(action==='evaluate')for(const [key] of columns){
    const row=form[key];
    body[key]={miss:row.outcome==='miss',false_alarm:row.outcome==='false_alarm',
      minutes:Number(row.minutes),seconds:Number(row.seconds),cost:Number(row.cost)};
  }
  return body;
}

const done={propose:'建议已提交',evaluate:'对照已保存',approve:'已批准试用',reject:'已退回',pause:'已暂停试用',resume:'已继续试用',rollback:'已回退'};
const detail=(e,fallback)=>typeof e.detail==='string'&&/[\u4e00-\u9fff]/.test(e.detail)?e.detail:fallback;

export default function IndustryImprovement({path,requestJSON,onClose,open}){
  const modal=useRef(null),body=useRef(null),url=path+'/improvements';
  const [data,setData]=useState(null),[form,edit]=useState(null);
  const [loading,load]=useState(true),[busy,lock]=useState(false),[attempt,reload]=useState(0);
  const [error,fail]=useState(''),[notice,notify]=useState(''),[retry,keep]=useState(null);
  useEffect(()=>{
    const el=modal.current;
    el.showModal();
    return ()=>el.close();
  },[]);
  useEffect(()=>{
    const request=new AbortController();
    load(true);fail('');notify('');
    requestJSON(url,{cache:'no-store',signal:request.signal})
      .then(result=>{if(!request.signal.aborted)setData(result);})
      .catch(e=>{if(!request.signal.aborted){
        setData(null);fail(detail(e,'暂时无法读取改进建议，请重试。'));
      }})
      .finally(()=>{if(!request.signal.aborted)load(false);});
    return ()=>request.abort();
  },[url,requestJSON,attempt]);
  function begin(action,item){
    fail('');keep(null);notify('');
    edit(action?{action,item,task:'',target:'',advice:'',agent:'',reason:'',baseline:{},candidate:{}}:null);
    body.current.scrollTop=0;
  }
  async function send(payload){
    if(busy)return;
    lock(true);fail('');notify('');
    try{
      const saved=await requestJSON(url,{method:'POST',body:JSON.stringify(payload)});
      if(!Array.isArray(saved?.items)||!Array.isArray(saved.cases))throw Error();
      const changed=saved.items.find(i=>i.id===payload.id);
      setData(saved);begin();
      notify(changed?.state==='rolled_back'?changed.notice:done[payload.action]);
    }catch(e){
      const certain=[400,401,403,404,409,422].includes(e.status);
      keep(certain?null:payload);
      fail(certain?detail(e,'未保存，请检查内容或返回列表刷新。'):'还未确认保存结果，请重试。');
      body.current.scrollTop=0;
    }finally{lock(false);}
  }
  const rows=items=>items.map(item=><Row key={item.id} item={item} begin={begin}
    show={id=>{onClose();open(id);}}/>);
  const history=data?.items.filter(i=>!current(i))||[];
  const cancel=()=>begin();
  return <dialog className="ia-improvement" ref={modal} aria-label="改进建议"
    onCancel={e=>{e.preventDefault();if(!busy)(form?cancel:onClose)();}}>
    <div className="ii-heading">
      <h2>{form?actions[form.action]:'改进建议'}</h2>
      {!form&&data&&<><button disabled={loading} onClick={()=>reload(n=>n+1)}>刷新</button>
        <button disabled={loading||!data.cases.length} className="ia-primary" onClick={()=>begin('propose')}>提出建议</button></>}
      <button disabled={busy} onClick={form?cancel:onClose}>{form?'返回':'关闭'}</button>
    </div>
    <div className="ii-body" ref={body}>
      {loading&&<p role="status">正在读取…</p>}
      {busy&&<p role="status">正在保存…</p>}
      {notice&&<div role="status" className="ii-feedback">{notice}</div>}
      {error&&<div role="alert">{error}
        {retry&&<button disabled={busy} onClick={()=>send(retry)}>重试保存</button>}
        {!data&&<button onClick={()=>reload(n=>n+1)}>重试</button>}
      </div>}
      {data&&!loading&&(form?<Editor {...{form,data,cancel}} disabled={busy||!!retry}
        patch={next=>edit(old=>({...old,...next}))} submit={selected=>send(command(form,selected,data))}/>:
        <>
          {!data.cases.length&&<small>暂无经人工复核归档的智能体任务。</small>}
          {data.cases.length>0&&!data.items.length&&<p className="ii-empty">暂无改进建议</p>}
          {rows(data.items.filter(current))}
          {history.length>0&&<section><h3>已结束 · {history.length}</h3>{rows(history)}</section>}
        </>)}
    </div>
  </dialog>;
}
