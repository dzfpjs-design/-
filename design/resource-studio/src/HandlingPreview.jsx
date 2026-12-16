import React, {useEffect, useRef, useState} from 'react';
import './handling.css';

export function targetFor(steps, step, alternate=false) {
  if(!step) return null;
  const id = alternate ? step.elseId || 'end' : step.nextId;
  if(id === 'end') return null;
  if(!id || id === 'auto') return steps[steps.indexOf(step)+1] || null;
  return steps.find(item=>item.id===id);
}
export function destinationLabel(steps, step, alternate=false) {
  const next = targetFor(steps, step, alternate);
  return next === null ? '结束流程' : next?.name || '去向待补充';
}

// Both surfaces read the actual node and edges. A draft never borrows a live task or permissions.
export function StepEvidence({step}){
  const quote=step.citation||step.citations?.[0]?.quote;
  if(quote)return <p>{quote}</p>;
  const previous=step.basisHistory?.at(-1);
  const before=previous?.citation||previous?.citations?.[0]?.quote;
  return <>{before&&<><strong>修改前的原文</strong><p>{before}</p></>}<p>{step.inferenceReason||(before?'岗位或步骤已调整，以当前配置为准。':'暂未关联原文')}</p></>;
}

export function StepBrief({step, actor}) {
  if (!step) return null;
  return <div className="handling-brief">
    <div><span className="handling-kicker">{step.agent==='人工确认'?'当前步骤':'处理环节'}</span>
    <span className="handling-owner">{[step.role||step.agent,actor].filter(Boolean).join(' · ')}</span></div>
    <h3>{step.name||'步骤名称待补充'}</h3>
    {step.purpose&&step.purpose.replace(/[；。;]+$/,'')!==step.name&&<p>{step.purpose}</p>}
    {step.output&&<p className="handling-output"><strong>需记录</strong>{step.output}</p>}
  </div>;
}

export function completedStepIds(receipts) {
  const done=new Set();
  for(const record of receipts){
    if(record.returned_to){
      done.delete(record.step_id);
      done.delete(record.returned_to);
    }else done.add(record.step_id);
  }
  return done;
}

export function FlowPath({steps, current, receipts=[], onSelect}) {
  const active=useRef(null);
  useEffect(()=>{
    const child=active.current;
    if(!child) return;
    const rail=child.parentElement;
    if(child.offsetLeft < rail.scrollLeft || child.offsetLeft+child.offsetWidth > rail.scrollLeft+rail.clientWidth)
      rail.scrollLeft=Math.max(0,child.offsetLeft-rail.clientWidth/3);
  },[current?.id]);
  const done=completedStepIds(receipts);
  return <ol className="handling-path" aria-label="流程步骤">{steps.map((s,i)=>{
    const selected=s.id===current?.id;
    const label=<><span>{done.has(s.id)&&!selected?'✓':i+1}</span><b title={s.name}>{s.name||'未命名步骤'}</b></>;
    return <li key={s.id} aria-current={selected?'step':undefined} ref={selected?active:null}>
      {onSelect?<button type="button" onClick={()=>onSelect(s)}>{label}</button>:<div>{label}</div>}
    </li>;
  })}</ol>;
}

export default function HandlingPreview({businessName,flow,selectedStepId,onClose}) {
  const steps=flow?.steps||[];
  const [at,setAt]=useState(selectedStepId);
  const step=steps.find(s=>s.id===at)||steps[0];
  const dialog=useRef(null);
  useEffect(()=>{
    const el=dialog.current;
    const restore=document.activeElement;
    el.showModal();
    return ()=>{el.close();restore?.focus?.();};
  },[]);
  function route(alternate) {
    const dest=targetFor(steps,step,alternate);
    const label=destinationLabel(steps,step,alternate);
    const prefix=step.condition?(alternate?'不满足':'满足'):'下一步';
    return dest?<button type="button" onClick={()=>setAt(dest.id)}>{prefix} → {label}</button>:<span>{prefix} → {label}</span>;
  }
  return <dialog className="handling-preview" ref={dialog} aria-labelledby="handling-preview-title"
    onCancel={e=>{e.preventDefault();onClose();}}>
    <div className="handling-dialog-head">
      <div><span>办理预览 · 当前草稿</span><h2 id="handling-preview-title">{businessName||'业务流程'}</h2></div>
      <button type="button" onClick={onClose}>返回编辑</button>
    </div>
    {step?<><FlowPath steps={steps} current={step} onSelect={s=>setAt(s.id)}/>
      <div className="handling-columns">
        <div className="handling-card"><StepBrief step={step}/>
          {step.agent==='人工确认'?<label>处理结果或核对说明<textarea disabled rows="3" placeholder="办理时在这里填写结果"/></label>:
           <p>{step.agent||'执行方待配置'} · {step.execution?.capability_id?'已选择执行能力，启用前仍需检查权限和资源':'执行条件须在生成前核对'}</p>}
          <div className="handling-next">{step.condition&&<strong>判断条件 · {step.condition}</strong>}
            {route(false)}{step.condition&&route(true)}</div>
        </div>
        <aside className="handling-card"><h3>办理依据</h3>
          <h4>启动条件</h4><p>{flow.trigger||'待补充'}</p>
          <h4>这一步的依据</h4><StepEvidence step={step}/>
          <h4>最终成果</h4><p>{flow.output||'待补充'}</p>
        </aside>
      </div></>:<p>请先添加流程步骤。</p>}
    <p className="handling-foot">仅预览流程与岗位，不会派发任务或操作设备。</p>
  </dialog>;
}
