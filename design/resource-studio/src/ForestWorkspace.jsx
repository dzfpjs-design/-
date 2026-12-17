import React, {useEffect, useRef, useState} from 'react';
import './forest-workspace.css';

const symbols={
 '资源巡护':'M12 3 5 13h3l-4 6h16l-4-6h3L12 3Zm0 16v3',
 '防火与灾害':'M12 22C4 22 2 15 6 10l2 3C12 9 9 6 13 2c0 5 7 7 7 13 0 4-3 7-8 7ZM9 21q-1-3 3-7 4 3 3 7',
 '病虫害':'M12 21c5 0 5-5 5-9S15 6 12 6s-5 2-5 6 0 9 5 9Zm-2-15L8 3m6 3 2-3M7 10 3 8m14 2 4-2M7 14H3m14 0h4M8 18l-4 2m12-2 4 2m-9-10h10m-5 0v11',
 '生物多样性':'M4 18C1 8 9 5 20 4c1 14-5 19-16 14Zm-2 4 14-13m-7 6v-5m2 3h5',
 '经营与碳汇':'M3 3v17h18M6 13l5-5 3 3 7-7m-5 0h5v5M8 17v-2m5 2v-3m5 3v-5',
 '林业政务':'M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h4',
 '生产与装备':'M4 5h8l2 9H4zm9 3h5l2 6h-6M8 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm13 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM8 18h7'
};
export const isForest=app=>app.businesses.some(b=>b.sheet);
const shorter={patrol:'巡护与图斑监管',pest:'病虫害监测预警',response:'应急辅助决策',equipment:'机械库与装备管理'};

export function Directory({app,locked,businessKey,select,start,children}){
  const [open,setOpen]=useState(!businessKey);
  if(!isForest(app))return children;
  const groups=new Map();
  app.businesses.forEach(b=>{
    const key=b.sheet?.group||'其他业务';
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push(b);
  });
  const active=app.businesses.find(b=>b.key===businessKey);
  return <>
    <section className="fw-directory ia-card">
      <div className="ia-bar"><h2>业务办理 <small>{app.businesses.length} 项</small></h2>
        <button className="fw-link" onClick={()=>setOpen(!open)} aria-expanded={open}>{open?'收起业务目录':'展开业务目录'}</button></div>
      {open&&<div className="fw-groups">{[...groups].map(([label,entries])=>
        <section key={label}>
          <h3><svg viewBox="0 0 24 24" aria-hidden="true"><path d={symbols[label]||symbols['林业政务']}/></svg>{label}</h3>
          <div>{entries.map(b=><button type="button" disabled={locked} key={b.key} title={b.name}
            aria-label={'办理'+b.name} onClick={()=>start(b)}>
            {shorter[b.sheet?.code]||b.name}<span aria-hidden="true">›</span></button>)}</div>
        </section>)}</div>}
    </section>
    <div className="ia-bar fw-heading"><h2>{active?active.name:'任务清单'}</h2>
      {active&&<button disabled={locked} onClick={()=>select('')}>全部业务</button>}</div>
    {children}
  </>;
}

export function Due({task}){
  const due=Date.parse(task.due_at+':00+08:00');
  const [now,setNow]=useState(()=>Date.now());
  useEffect(()=>{const id=setInterval(()=>setNow(Date.now()),30000);return ()=>clearInterval(id);},[]);
  if(!task.due_at||task.status==='completed')return null;
  return <small className={due-now<=86400000?'fw-urgent':''}>{due<now?'已逾期':due-now<=86400000?'即将到期':'限办至'} {task.due_at.replace('T',' ')}</small>;
}

function FormField({field:f,value,update}){
  const common={'aria-label':f.label,'aria-required':f.required,value:value??'',onChange:e=>update(e.target.value)};
  return <label>{f.label}{!f.required&&<span>（选填）</span>}
    {f.kind==='select'?<select {...common}>
      <option value="">请选择</option>{f.choices.map(choice=><option key={choice}>{choice}</option>)}
    </select>:<input {...common} type={{date:'date',datetime:'datetime-local'}[f.kind]||'text'}
      maxLength={600} inputMode={f.kind==='number'?'decimal':undefined}
      placeholder={f.kind==='number'?'填写数值':undefined}/>}
    {f.hint&&<small>{f.hint}</small>}
  </label>;
}

export function Entry({biz,task,step,base,requestJSON,draft,patch,locked}){
  const [waiting,setWaiting]=useState(false),[warning,warn]=useState(''),[text,setText]=useState('');
  const latest=useRef(null);
  latest.current={draft,patch,locked};
  const seq=useRef(0),generated=useRef(task.draft_advice||'');
  useEffect(()=>()=>{seq.current++;},[]);
  const fields=biz.sheet?.fields[biz.steps.indexOf(step)];
  if(!fields?.length)return null;
  const answers=draft.answers||{};
  const change=(key,value)=>{
    seq.current++;setWaiting(false);warn('');setText('');
    const replace=generated.current&&draft.note===generated.current;
    patch({answers:{...answers,[key]:value},...(replace?{note:''}:{})});
  };
  async function review(){
    const n=++seq.current;
    setWaiting(true);warn('');setText('');
    try{
      const reply=await requestJSON(base+'/suggestion',{method:'POST',
        body:JSON.stringify({step_id:step.id,version:task.version,answers})});
      if(n!==seq.current)return;
      if(!reply?.suggestion||reply.version!==task.version)throw Error('任务已更新，请刷新后重新核对。');
      const current=latest.current;
      if(!current.locked&&(!current.draft.note||current.draft.note===generated.current)){
        generated.current=reply.suggestion;current.patch({note:reply.suggestion});
      }
      setText(reply.suggestion);
    }catch(e){if(n===seq.current)warn(e.message||'暂时无法核对，请重试。');}
    finally{if(n===seq.current)setWaiting(false);}
  }
  const plan=fields.some(f=>f.key==='plan_ref')&&task.object_record?.source_plan;
  const inherited=task.object_record?.suggested||{};
  const fill=Object.fromEntries(fields.filter(f=>!answers[f.key]&&inherited[f.key]).map(f=>[f.key,inherited[f.key]]));
  return <div className="fw-entry">
    {plan&&<aside className="fx-reminder"><b>上游经营计划 · {plan.title}</b>
      {plan.revised?<p>原意见已更正，请查看最新核验记录。</p>:<p>{plan.assignment}</p>}
      <small>请按造林批复填写批准计划编号和作业范围。</small>
    </aside>}
    {!!Object.keys(fill).length&&<button className="io-apply" disabled={locked||waiting} type="button"
      onClick={()=>{seq.current++;setText('');patch({answers:{...answers,...fill}});}}>带入已核验资料</button>}
    <div className="fw-fields">{fields.map(f=><FormField key={f.key} field={f} value={answers[f.key]} update={v=>change(f.key,v)}/>)}</div>
    {!task.automation&&<div className="fw-review"><button type="button" onClick={review} disabled={waiting||locked}>
      {waiting?'正在核对…':warning?'重新核对':'核对并生成建议'}</button>
      {text&&draft.note===text&&<small role="status">建议已填入，可修改后提交</small>}
    </div>}
    {warning&&<div role="alert">{warning}</div>}
    {text&&draft.note!==text&&!draft.note.includes(text)&&<div className="ia-route">{text}
      <button type="button" disabled={draft.note.length+text.length>=5000}
        onClick={()=>patch({note:[draft.note,text].filter(Boolean).join('\n')})}>追加至办理意见</button></div>}
  </div>;
}

export function RecordFields({biz,item}){
  const idx=biz.steps.findIndex(s=>s.id===item.step_id);
  const fields=biz.sheet?.fields[idx]?.filter(f=>item.answers?.[f.key]);
  if(!fields?.length)return null;
  return <details className="fw-record"><summary>查看填报内容（{fields.length}）</summary>
    <dl>{fields.map(f=><div key={f.key}><dt>{f.label}</dt>
      <dd>{f.kind==='datetime'?item.answers[f.key].replace('T',' '):item.answers[f.key]}</dd></div>)}</dl>
    {item.suggestion&&item.suggestion!==item.note&&<small>办理时的建议　{item.suggestion}</small>}
  </details>;
}

export function Related({app,biz,task,locked,open,create}){
  const options=(task.object_record?.follow||biz.sheet?.follow_up||[])
    .filter(code=>!(task.incident_evidence?.fire&&code==='response')).map(code=>app.businesses.find(b=>b.sheet?.code===code)).filter(Boolean);
  const allow=task.history.length&&(task.status==='completed'||(task.can_handle&&task.status==='in_progress'))&&options.length;
  const [choice,choose]=useState(options[0]?.key||'');
  const cards=[task.parent,...(task.children||[])].filter(r=>r&&!task.object_record?.related.some(c=>c.task===r.id));
  if(!cards.length&&!allow)return null;
  const card=(r,type)=><button key={r.id} type="button" disabled={locked} className="fw-other" onClick={()=>open(r.id)}>
    <small>{type} · {r.business} · {r.stage}</small>
    <b>{r.title} ›</b>{type==='来源'&&r.result&&<small>{r.result}</small>}
  </button>;
  return <section className="ia-card fw-related">
    <h3>关联任务</h3>
    {cards.map(c=>card(c,c===task.parent?'来源':'后续'))}
    {!!allow&&<div className="fw-next"><select aria-label="后续业务" disabled={locked} value={choice} onChange={e=>choose(e.target.value)}>
      {options.map(b=><option value={b.key} key={b.key}>{b.name}</option>)}</select>
      <button disabled={locked} onClick={()=>create(options.find(b=>b.key===choice),task)}>发起关联任务</button></div>}
  </section>;
}
