import React,{useEffect,useState} from 'react';
import './industry-object.css';

const day=iso=>new Date(iso).toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
const validity=item=>item?.withdrawn?'已撤回':item?.until<day(Date.now())?'已过期':'有效至 '+item?.until;

export function ObjectChoice({base,requestJSON,values,patch,code}){
  const [rows,setRows]=useState([]),[failed,fail]=useState(false),[retry,setRetry]=useState(0);
  const subject=values.subject.trim();
  useEffect(()=>{
    let here=true;
    setRows([]);fail(false);
    if(!subject)return;
    const timer=setTimeout(async()=>{
      try{
        const data=await requestJSON(base+'/objects',{method:'POST',body:JSON.stringify({subject})});
        if(here)setRows(data.items.filter(x=>(code==='wildlife')===(x.code==='wildlife')));
      }catch{if(here)fail(true);}
    },350);
    return ()=>{here=false;clearTimeout(timer);};
  },[base,subject,code,retry,requestJSON]);
  if(!subject||!rows.length&&!failed&&!values.object_ref)return null;
  const chosen=rows.find(x=>x.task===values.object_ref);
  return <div className="io-pick">
    {failed?<div role="alert">档案暂时无法读取 <button type="button" onClick={()=>setRetry(n=>n+1)}>重新查询</button></div>:
      <label>沿用已有档案<select value={values.object_ref||''} onChange={e=>patch({object_ref:e.target.value||undefined})}>
        <option value="">单独建档</option>
        {rows.map(x=><option key={x.task} value={x.task}>{x.business} · {x.title} · {day(x.latest.at)}</option>)}
      </select></label>}
    {chosen&&<small>{chosen.latest.note}　{validity(chosen.latest)}</small>}
    {!chosen&&values.object_ref&&<button type="button" onClick={()=>patch({object_ref:undefined})}>取消沿用档案</button>}
  </div>;
}

function ObjectReview({record,scope,locked,requestJSON,base,refresh,planting}){
  const key=scope+':objectReview:'+base+':'+record.revisions.length;
  const [active,edit]=useState(false),[busy,save]=useState(false),[error,warn]=useState('');
  const [form,setForm]=useState(()=>{
    try{const saved=JSON.parse(sessionStorage.getItem(key)); if(saved)return saved;}catch{}
    return {reason:'',note:'',until:record.valid?record.current.until:day(Date.now()+365*86400000),withdrawn:false};
  });
  function change(patch){
    const next={...form,...patch,request_id:crypto.randomUUID()};
    setForm(next);warn('');
    try{sessionStorage.setItem(key,JSON.stringify(next));}catch{warn('未能暂存，请在离开前保存。');}
  }
  async function submit(e){
    e.preventDefault();
    if(busy||locked||!form.request_id)return;
    save(true);warn('');
    try{
      const data=await requestJSON(base+'/object-review',{method:'POST',
        body:JSON.stringify({...form,version:record.revisions.length})});
      if(!(data?.revisions?.length>record.revisions.length))throw Error('未能读回结论，请重新核对。');
      try{sessionStorage.removeItem(key);}catch{}
      edit(false);refresh();
    }catch(e){warn(e.detail||e.message||'暂时无法保存，请重试。');}
    finally{save(false);}
  }
  return active?<form className="io-edit" onSubmit={submit}><fieldset disabled={locked||busy}>
    <label>核验结论<textarea required maxLength={1200} value={form.note} rows={2} onChange={e=>change({note:e.target.value})}/></label>
    <label>核验依据及变更原因<textarea required maxLength={600} rows={2} value={form.reason}
      onChange={e=>change({reason:e.target.value})}/></label>
    <label>结论有效至<input type="date" required disabled={form.withdrawn} min={day(Date.now())}
      value={form.until} onChange={e=>change({until:e.target.value})}/></label>
    <label className="ia-inline"><input type="checkbox" checked={form.withdrawn}
      onChange={e=>change({withdrawn:e.target.checked,until:form.until||day(Date.now())})}/>撤回结论，后续不再引用</label>
    {error&&<p role="alert">{error}</p>}
    <div className="ia-actions"><button type="button" onClick={()=>edit(false)}>取消</button>
      <button className="ia-primary" disabled={!form.note.trim()||!form.reason.trim()}>{busy?'保存中…':form.withdrawn?'确认撤回':'保存核验结论'}</button></div>
  </fieldset></form>:<button disabled={locked} onClick={()=>edit(true)}>
    {planting?'复核恢复情况':record.current?.withdrawn?'重新核验':'补充或更正结论'}</button>;
}

function Facts({items}){
  return !items?.length?null:<dl className="io-facts">
    {items.map(({label,value})=><div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
  </dl>;
}

export function ObjectPanel({task,biz,scope,base,requestJSON,locked,open,refresh}){
  const record=task.object_record;
  if(!record||!record.current&&!record.related.length&&!record.editable)return null;
  const {current,related,editable,revisions}=record;
  return <section className="ia-card io-panel" aria-label="对象档案">
    <h3>对象档案 <small>{task.subject}</small></h3>
    {current&&<div className="io-current">
      <b>{revisions.length===1?'归档意见':'最新核验'}</b><small>{validity(current)}</small>
      <Facts items={record.facts}/>
      <p>{current.note}</p>
      {current.reason&&<p>依据　{current.reason}</p>}
      <small>{current.role} · {day(current.at)}</small>
    </div>}
    {editable&&<ObjectReview key={revisions.length} planting={biz.sheet?.code==='planting'}
      {...{record,scope,base,requestJSON,locked,refresh}}/>}
    {revisions.length>1&&<details><summary>历次意见 · {revisions.length-1}</summary>
      {revisions.slice(0,-1).reverse().map((v,i)=><div className="io-old" key={i}>
        <small>{day(v.at)} · {v.role} · {v.withdrawn?'已撤回':'已更新'}</small><p>{v.note}</p>{v.reason&&<p>{v.reason}</p>}
      </div>)}</details>}
    {related.map(r=><button type="button" className="io-row" disabled={locked} key={r.task} onClick={()=>open(r.task)}>
      <b>{r.origin?'来源 · ':''}{r.business} ›</b>
      <small>{r.title}{r.photos?' · 照片 '+r.photos+' 张':''}</small>
      {r.latest?<><Facts items={r.facts}/><p>{r.latest.note}</p>{r.latest.reason&&<p>依据　{r.latest.reason}</p>}
        <small>{day(r.latest.at)} · {validity(r.latest)}</small></>:<small>{r.completed?'已归档':'办理中'}</small>}
    </button>)}
  </section>;
}
