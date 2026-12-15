import React,{useEffect,useRef,useState} from 'react';
import {FlowPath,StepBrief,destinationLabel,StepEvidence} from './HandlingPreview';
import {scopedPreparationRequester} from './understanding-preparation-contract.mjs';
import './handling.css';

function validateTrial(row,flow,business) {
 if(!row||row.business!==business||row.candidate_key!==flow.candidateKey||!Number.isInteger(row.version)||
   !row.id||!Array.isArray(row.history)||!['active','completed'].includes(row.status)||
   (row.status==='active'&&!flow.steps.some(s=>s.id===row.current_step_id)))
  throw Error('试办记录与当前流程不一致，请重新核对。');
 return row;
}

export default function ScenarioTrial({account,flow,business,prepareDraft,request,sourceValid=true,onClose}) {
 const dialog=useRef(null),serial=useRef(0),lock=useRef(false);
 const [trial,setTrial]=useState(null),[busy,setBusy]=useState(true),[loaded,setLoaded]=useState(false);
 const [error,setError]=useState(''),[note,setNote]=useState(''),[choice,setChoice]=useState(''),[notice,setNotice]=useState('');
 const [discard,setDiscard]=useState(false),[retry,setRetry]=useState(null);
 const url='/setup/candidates/'+encodeURIComponent(flow.candidateKey)+'/trial';
 const step=trial?flow.steps.find(s=>s.id===trial.current_step_id):flow.steps[0];
 const chosen=choice===''?null:choice==='yes';
 const dirty=!!step&&(note!==(trial?.note||'')||chosen!==(trial?.condition_met??null));
 const completed=trial?.status==='completed';
 const edited=dirty||!!retry;
 function close(){if(lock.current)return;if(edited)setDiscard(true);else onClose();}
 function update(row){
   setTrial(row);
   setNote(row?.note||'');
   setChoice(typeof row?.condition_met==='boolean'?(row.condition_met?'yes':'no'):'');
   setLoaded(true);setDiscard(false);setRetry(null);
 }
 async function load(){
   const seq=++serial.current;
   setError('');setBusy(true);
   try{
     const send=scopedPreparationRequester(account,request);
     const revision=await prepareDraft();
     if(seq!==serial.current)return;
     const data=await send(url+'?revision='+revision);
     if(seq===serial.current)update(data.trial===null?null:validateTrial(data.trial,flow,business));
   }catch(e){if(seq===serial.current)setError(e.message||'暂时无法读取试办记录。');}
   finally{if(seq===serial.current)setBusy(false);}
 }
 useEffect(()=>{
   const el=dialog.current,before=document.activeElement;
   el.showModal();load();
   return ()=>{serial.current++;el.close();before?.focus?.();};
 },[]);
 useEffect(()=>{
   function warn(e){e.preventDefault();e.returnValue='';}
   if(edited||busy&&loaded)window.addEventListener('beforeunload',warn);
   return ()=>window.removeEventListener('beforeunload',warn);
 },[edited,busy,loaded]);
 async function submit(action,original){
   if(lock.current||!sourceValid||!loaded||!step)return;
   lock.current=true;
   const seq=++serial.current;
   setError('');setBusy(true);setNotice('');setDiscard(false);
   let body;
   try{
     const send=scopedPreparationRequester(account,request);
     const revision=await prepareDraft();
     if(seq!==serial.current)return;
     body=original||{revision,request_id:crypto.randomUUID(),action,trial_id:trial?.id??null,
        version:trial?.version||0,step_id:trial?step.id:null,note,condition_met:chosen};
     if(revision!==body.revision)throw Error('配置已变更，请关闭后重新核对。');
     const data=await send(url,{method:'POST',body:JSON.stringify(body)});
     if(seq!==serial.current)return;
     const saved=validateTrial(data.trial,flow,business);
     if(trial&&saved.id!==trial.id)throw Error('返回的试办记录不匹配。');
     update(saved);
     setNotice(action==='save'?'已保存，可稍后继续。':action==='advance'?'该步结果已保存。':'');
   }catch(e){if(seq===serial.current){setError(e.message||'保存结果暂未核实。');if(body)setRetry(body);}}
   finally{lock.current=false;if(seq===serial.current)setBusy(false);}
 }
 return <dialog className="handling-preview scenario-trial" aria-labelledby="trial-heading" ref={dialog}
    onCancel={e=>{e.preventDefault();close();}}>
   <div className="handling-dialog-head"><div><span>个人试办 · 不派单、不操作设备</span><h2 id="trial-heading">{business}</h2></div>
     <button type="button" onClick={close} disabled={busy&&loaded}>关闭试办</button></div>
   {discard&&<div role="alert">本次输入尚未核实保存。<button type="button" onClick={()=>setDiscard(false)}>继续填写</button>
     <button type="button" onClick={onClose}>放弃未保存输入并关闭</button></div>}
   {!sourceValid&&<p role="alert">资料状态已变化，请先保留填写内容并重新核对原件。</p>}
   {error&&<p role="alert">{error} {!loaded?<button type="button" onClick={load}>重试读取</button>:retry&&
     <button type="button" disabled={!sourceValid||busy} onClick={()=>submit(retry.action,retry)}>核对并重试本次提交</button>}</p>}
   {!loaded&&busy&&<p role="status">读取试办记录…</p>}
   {loaded&&<>
    <FlowPath steps={flow.steps} current={step} receipts={trial?.history||[]}/>
    <div className="handling-columns">
     <div className="handling-card">
       {completed?<><h3>试办完成</h3><p>共记录 {trial.history.length} 个步骤。结果只用于核对流程。</p></>:
       <><StepBrief step={step}/>
        {!trial?<><p>从第一步开始，由你逐步核对处理结果。记录保存到当前工作区，仅本人可继续。</p>
          <button type="button" className="trial-primary" disabled={!sourceValid||busy||!!retry} onClick={()=>submit('start')}>开始试办</button></>:
        <>
         <label htmlFor="trial-answer">{step.agent==='人工确认'?'试办处理意见':'预期处理结果（由你填写）'}</label>
         <textarea maxLength={2000} id="trial-answer" rows="4" value={note} disabled={!sourceValid||busy||!!retry} onChange={e=>{setNote(e.target.value);setNotice('');}}/>
         {step.condition&&<label>{step.condition}
           <select aria-label="试办分支" value={choice} disabled={!sourceValid||busy||!!retry} onChange={e=>{setChoice(e.target.value);setNotice('');}}>
             <option value="">选择判断结果</option>
             <option value="yes">满足 → {destinationLabel(flow.steps,step)}</option>
             <option value="no">不满足 → {destinationLabel(flow.steps,step,true)}</option>
           </select>
         </label>}
         <div className="handling-next">
           <button type="button" disabled={!sourceValid||busy||!!retry||!dirty} onClick={()=>submit('save')}>保存试办草稿</button>
           <button type="button" className="trial-primary" disabled={!sourceValid||busy||!!retry||!note.trim()||!!step.condition&&chosen===null} onClick={()=>submit('advance')}>提交本步结果</button>
         </div>
        </>}
       </>}
       {notice&&<p role="status">{notice}</p>}
     </div>
     <aside className="handling-card">
       {step&&<><h3>核对依据</h3><StepEvidence step={step}/></>}
       <h3>试办记录</h3>
       {!trial?.history.length?<p>暂无已完成步骤</p>:trial.history.map((h,i)=><div key={i}><strong>{i+1} · {h.name}</strong><p>{h.note}</p></div>)}
     </aside>
    </div>
   </>}
 </dialog>;
}
