import React,{useEffect,useRef,useState} from 'react';
import {json} from './runtime-api';
import {scopedPreparationRequester} from './understanding-preparation-contract.mjs';
import {businessNames} from './business-schema';
import {candidateNameKey} from './report-candidate-draft.mjs';
import './material-scenarios.css';

export default function MaterialScenarios({material,workspace,account,Btn,onApply,onResume}) {
 const [open,setOpen]=useState(false);
 const [busy,setBusy]=useState('');
 const [error,setError]=useState('');
 const [plan,setPlan]=useState(null);
 const [chosen,setChosen]=useState([]);
 const dialog=useRef(null), request=useRef(null);
 const {id,version,hash,engine}=material;
 const names=new Set(businessNames(workspace).map(candidateNameKey));
 const exists=c=>names.has(candidateNameKey(c.name));
 const saved=workspace.businessCandidates;
 const items=plan?.bundle?.candidates||[];
 const available=items.filter(c=>!exists(c));
 const selected=available.filter(c=>chosen.includes(c.key));
 const saving=busy==='save';
 useEffect(()=>{
   if(!open)return;
   const el=dialog.current, before=document.activeElement;
   el.showModal();
   return ()=>{request.current?.abort();el.close();before?.focus?.();};
 },[open]);
 function close(){
   if(saving)return;
   request.current?.abort();setBusy('');setError('');setOpen(false);
 }
 async function suggest(){
   request.current?.abort();
   const token=request.current=new AbortController();
   setOpen(true);setBusy('reading');setError('');setPlan(null);setChosen([]);
   try{
     const send=scopedPreparationRequester(account,json);
     const data=await send('/setup/candidates/from-material',{method:'POST',signal:token.signal,body:JSON.stringify({id,version,hash,engine})});
     if(token.signal.aborted)return;
     if(data.bundle&&['id','version','hash','engine'].some(k=>data.bundle.material?.[k]!==material[k]))throw Error('资料版本已变化，请刷新资料后重试。');
     setPlan(data);
     setChosen((data.bundle?.candidates||[]).filter(c=>!exists(c)).map(c=>c.key));
   }catch(e){if(!token.signal.aborted)setError(e.message||'未能读取这份资料。');}
   finally{if(!token.signal.aborted)setBusy('');}
 }
 async function apply(){
   if(busy||!selected.length)return;
   setBusy('save');setError('');
   try{await onApply(plan,selected.map(c=>c.key));}
   catch(e){setError(e.message||'保存未完成，请重试。');}
   finally{setBusy('');}
 }
 if(material.archived||!material.id||!material.engine||!onApply||!['admin','operator'].includes(account?.role))return null;
 if(saved?.material?.id===id)return <Btn primary onClick={onResume}>继续核对业务建议</Btn>;
 if(material.status!=='parsed'&&!(material.status==='needs_input'&&material.engine==='native-docx-v1'))return null;
 return <>
   <Btn primary onClick={suggest}>从这份资料提取业务</Btn>
   {open&&<dialog ref={dialog} className="scenario-dialog" aria-labelledby="scenario-heading" onCancel={e=>{e.preventDefault();close();}}>
     <div className="scenario-head"><div><h2 id="scenario-heading">选择要配置的业务</h2>
       <p>{material.name}</p></div><button type="button" disabled={saving} onClick={close}>关闭</button></div>
     <div className="scenario-list">
       {busy==='reading'&&<p role="status">正在查找软件架构与业务场景…</p>}
       {error&&<p role="alert">{error} {!plan&&<Btn onClick={suggest}>重试</Btn>}</p>}
       {plan&&<>
         {plan.architecture.length>0&&<details className="scenario-architecture">
           <summary>系统架构与智能体分工 · {plan.architecture.length} 处原文</summary>
           {plan.architecture.map(a=><div key={a.block_id}><strong>{a.title}</strong><p>{a.quote}</p></div>)}
         </details>}
         {plan.warnings.map((w,i)=><p role="status" key={i}>{w}</p>)}
         {saved&&<p role="alert">已有一份业务建议。请先核对已保存的内容，本次不会覆盖。</p>}
         {items.length>0&&<div className="scenario-all"><strong>{plan.groups.length} 组 · {items.length} 项业务</strong>
         <button type="button" disabled={saving||!!saved} onClick={()=>setChosen(selected.length===available.length?[]:available.map(c=>c.key))}>{selected.length===available.length?'取消全选':'全选'}</button></div>}
         {plan.groups.map(group=><section key={group.keys[0]}>
           <h3>{group.name}</h3>
           {items.filter(c=>group.keys.includes(c.key)).map(c=><div className="scenario-item" key={c.key}>
             <label><input type="checkbox" disabled={saving||!!saved||exists(c)} checked={!exists(c)&&chosen.includes(c.key)}
               onChange={e=>setChosen(e.target.checked?[...chosen,c.key]:chosen.filter(key=>key!==c.key))}/>
               {c.name}{exists(c)&&' · 已有业务'}</label>
             <details><summary>{c.steps.length} 步 · 查看建议与依据</summary>
               <ol>{c.steps.map(s=><li key={s.key}>{s.name} <small>{s.role||s.agent}</small></li>)}</ol>
               {c.sources.map((s,i)=><blockquote key={i}>{s.quote}</blockquote>)}
             </details>
           </div>)}
         </section>)}
       </>}
     </div>
     <div className="scenario-submit"><span>本地提取 · 流程与岗位需确认</span>
       {saved?<Btn onClick={onResume}>查看已保存建议</Btn>:
         <Btn primary disabled={!!busy||!selected.length} onClick={apply}>{saving?'正在保存…':'加入并核对流程（'+selected.length+'）'}</Btn>}
     </div>
   </dialog>}
 </>;
}
