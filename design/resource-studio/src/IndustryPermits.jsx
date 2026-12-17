import React,{useEffect,useRef,useState} from 'react';
import './industry-permits.css';

function parseBoundary(value){
  if(!value.trim())return [];
  const points=value.trim().split(/[\n;；]+/).map(line=>line.trim().split(/[,，\s]+/));
  if(points.length>101||points.some(pair=>pair.length!==2||pair.some(axis=>! /^-?\d{1,3}(\.\d{1,7})?$/.test(axis))))
    throw Error('每行填写一组经度、纬度，最多 7 位小数。');
  return points;
}

const asText=points=>points?.map(point=>point.join(', ')).join('\n')||'';
const when=value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
function MapPreview({approved=[],change=[]}){
  const all=[...approved,...change];
  if(!all.length)return null;
  const extents=i=>{
    const values=all.map(pt=>Number(pt[i]));
    return [Math.min(...values),Math.max(...values)];
  };
  const [west,east]=extents(0),[south,north]=extents(1);
  const scale=Math.min(300/(east-west),128/(north-south));
  const draw=points=>points.map(([x,y])=>[160+(x-(west+east)/2)*scale,74+((north+south)/2-y)*scale].join(',')).join(' ');
  return <figure className="permit-map">
    <svg viewBox="0 0 320 148" role="img" aria-label="地块边界对照">
      {approved.length>0&&<polygon points={draw(approved)} stroke="#047857" fill="#10b98126" strokeWidth="2"/>}
      {change.length>0&&<polygon points={draw(change)} stroke="#b45309" fill="#fb923c40" strokeWidth="2" strokeDasharray="5 2"/>}
    </svg>
    <figcaption>{!!approved.length&&<span>━ 批准边界</span>}{!!change.length&&<span>┅ 变化边界</span>}</figcaption>
    <details><summary>查看拐点坐标</summary>
      {!!approved.length&&<pre>批准边界{'\n'}{asText(approved)}</pre>}
      {!!change.length&&<pre>变化边界{'\n'}{asText(change)}</pre>}
    </details>
  </figure>;
}

function Plan({permit,open,locked}){
  const p=permit.plan;
  return <div className="permit-plan">
    <b>{permit.number}　{p.scope}</b><small>有效期　{permit.start} 至 {permit.end}</small>
    <small>批准计划　{p.plan_ref} · {p.planned_area} 亩</small>
    {p.method&&<small>{p.method}</small>}
    {p.start_at&&<small>计划作业　{p.start_at.replace('T',' ')} 至 {p.end_at?.replace('T',' ')}</small>}
    {p.work_log&&<small>作业记录　{p.work_log}</small>}
    {permit.task_id&&<button type="button" disabled={locked} onClick={()=>open(permit.task_id)}>查看作业单 · {permit.title}</button>}
  </div>;
}

function Record({item,plan,open,locked}){
  if(item.restricted)return <p>无权查看原批文，请联系负责人。</p>;
  if(item.action==='withdraw')return <p>已撤销登记 · {item.reason}</p>;
  if(item.action==='register')return <>
    <Plan permit={{...item,plan}} {...{open,locked}}/>
    {item.reason&&<small>更正原因　{item.reason}</small>}
    {item.boundary.length>0?<MapPreview approved={item.boundary}/>:<small>未登记批准边界</small>}
  </>;
  const prior=item.permit&&!item.permit.current;
  return <>
    <b className={item.position==='范围内'&&item.timing==='有效期内'?'permit-ok':'permit-check'}>
      {prior?'原比对 · ':''}{item.position} · {item.timing}
    </b>
    {prior&&<p className="permit-check">原批文已更正或撤销，请重新比对。</p>}
    <p>{item.basis}</p>
    <MapPreview approved={item.permit?.boundary} change={item.boundary}/>
    {item.permit&&<Plan permit={item.permit} {...{open,locked}}/>}
  </>;
}

export default function IndustryPermits({task,base,...props}){
  return <PermitPanel key={base} task={task} url={base+'/permits'} {...props}/>;
}

function PermitPanel({task,url,requestJSON,locked,open,apply,basis,revision}){
  const [data,setData]=useState(null),[edit,setEdit]=useState(null),[busy,setBusy]=useState(false);
  const [error,setError]=useState(''),[hint,setHint]=useState('');
  const active=useRef(null),pending=useRef(null),draft=useRef();
  draft.current={basis,apply};
  const latest=data?.history[0],harvest=data?.kind==='harvest';
  const canEdit=data?.can_write&&(harvest||task.can_handle);
  const disabled=locked||busy;
  const selection=data?.candidates.find(item=>item.id===edit?.permit_id);
  async function load(payload,adopt=false){
    active.current?.abort();
    const controller=active.current=new AbortController();
    setBusy(true);setError('');setHint('');
    try{
      const result=await requestJSON(url,{cache:'no-store',signal:controller.signal,
        ...(payload?{method:'POST',body:JSON.stringify(payload)}:{})});
      if(controller.signal.aborted)return;
      setData(result);
      if(payload){
        setEdit(null);pending.current=null;
        setHint(payload.action==='compare'?'比对结果已保存':payload.action==='withdraw'?'登记已撤销':'批文已登记');
      }
      if(adopt){
        const top=result.history[0];
        if(!result.can_write||!result.can_apply||result.revision!==data.revision||
           !top?.basis||top.permit?.current===false){
          setError('资料有变化，请重新核对。');return;
        }
        if(adopt==='confirm'){
          draft.current.apply({},result.revision);setHint('已核对比对结果');return;
        }
        const prior=new Set(result.history.slice(1).map(r=>r.basis).filter(Boolean));
        prior.delete(top.basis);
        const present=[...prior].sort((a,b)=>b.length-a.length)
          .reduce((text,old)=>text.replaceAll(old,''),draft.current.basis||'').trim();
        const combined=present.includes(top.basis)?present:[present,top.basis].filter(Boolean).join('\n');
        if(combined.length>600){setError('追加后超过 600 字，请先精简原依据。');return;}
        draft.current.apply({basis:combined},result.revision);setHint('已填入依据，请核对并选择比对结果。');
      }
    }catch(e){
      if(!controller.signal.aborted){
        if([401,403,404].includes(e.status)){setData(null);setEdit(null);}
        setError(typeof e.detail==='string'?e.detail:'暂时无法核对记录，请重试。');
      }
    }finally{
      if(!controller.signal.aborted)setBusy(false);
    }
  }
  useEffect(()=>{load();return ()=>active.current?.abort();},[task.version]);
  function start(action){
    setError('');setHint('');
    const old=action==='register'&&latest?.action==='register'?latest:{};
    setEdit({action,number:old.number||'',start:old.start||'',end:old.end||'',reason:'',verified:false,
      observed:latest?.observed||'',permit_id:data.candidates.length?'':'none',
      coordinates:asText(action==='compare'?latest?.boundary:old.boundary),revision:data.revision,version:task.version});
  }
  function save(e){
    e.preventDefault();
    try{
      const {action,number,start,end,reason,verified,observed,permit_id,version,revision}=edit;
      const body={action,version,revision};
      if(action==='withdraw')body.reason=reason;
      else{
        body.boundary=parseBoundary(edit.coordinates);
        if(harvest)Object.assign(body,{number,start,end,reason,verified});
        else Object.assign(body,{observed:observed||null,permit_id:permit_id==='none'?null:permit_id});
      }
      const key=JSON.stringify(body);
      if(pending.current?.key!==key)pending.current={key,id:crypto.randomUUID()};
      load({...body,request_id:pending.current.id});
    }catch(e){setError(e.message);}
  }
  const field=key=>({value:edit[key],onChange:e=>setEdit({...edit,[key]:e.target.value})});
  return <section className="ia-card ia-permits" aria-label="作业批文">
    <div className="ia-bar"><b>{harvest?'采伐批文':'批文与图斑比对'}</b>
      <button type="button" disabled={disabled} onClick={()=>load()}>刷新批文</button>
    </div>
    {busy&&<small role="status">正在核对…</small>}
    {error&&<p role="alert">{error}</p>}{hint&&<p role="status">{hint}</p>}
    {data&&!edit&&<>
      {latest?<Record item={latest} plan={data.plan} {...{open,locked:disabled}}/>:
        <small>{harvest?(data.plan.plan_ref?'尚未登记批文':'请先核对批准范围'):
          data.candidates.length?'找到 '+data.candidates.length+' 份候选批文，请核对地块和作业单':'未找到同一对象的批文'}</small>}
      {!harvest&&data.candidates.length>0&&<details>
        <summary>查看候选批文 · {data.candidates.length} 份</summary>
        {data.candidates.map(item=><Plan key={item.id} permit={item} {...{open,locked:disabled}}/>)}
      </details>}
      {canEdit&&<div className="ia-actions">
        {harvest?<><button type="button" disabled={disabled} onClick={()=>start('register')}>
          {latest?.action==='register'?'更正批文':'登记批文'}</button>
          {latest?.action==='register'&&<button type="button" disabled={disabled} onClick={()=>start('withdraw')}>撤销登记</button>}</>:
          <><button type="button" disabled={disabled} onClick={()=>start('compare')}>比对变化</button>
          {data.can_apply&&latest?.basis&&latest.permit?.current!==false&&apply&&
            <><button type="button" disabled={disabled} onClick={()=>load(null,true)}>
              {basis&&data.history.slice(1).some(r=>r.basis&&basis.includes(r.basis))?'更新比对依据':basis?'追加比对依据':'填入比对依据'}</button>
            {basis&&data.revision!==revision&&!data.history.slice(1).some(r=>r.basis&&basis.includes(r.basis))&&
              <button type="button" disabled={disabled} onClick={()=>load(null,'confirm')}>已核对，保留手填依据</button>}</>}</>}
      </div>}
      {data.history.length>1&&<details><summary>历史记录 · {data.history.length-1} 条</summary>
        {data.history.slice(1).map(item=><div key={item.revision}><small>{when(item.at)}</small>
          <Record {...{item,open,locked:disabled}} plan={data.plan}/></div>)}</details>}
    </>}
    {edit&&data&&<form onSubmit={save}><fieldset disabled={disabled}>
      {edit.action==='register'?<>
        <small>{data.plan.plan_ref}　{data.plan.scope}</small>
        <label>批文编号<input required maxLength={100} {...field('number')}/></label>
        <div className="permit-days">
          <label>有效期起<input type="date" required {...field('start')}/></label>
          <label>有效期止<input type="date" required {...field('end')}/></label>
        </div>
      </>:edit.action==='compare'?<>
        <label>作业批文<select required {...field('permit_id')}>
          <option value="" disabled>请选择批文</option>
          {data.candidates.map(v=><option key={v.id} value={v.id}>{v.number} · {v.plan.scope} · {v.start} 至 {v.end} · {v.title}</option>)}
          <option value="none">暂无可核对批文</option>
        </select></label>
        {selection&&<Plan permit={selection} {...{open,locked:disabled}}/>}
        <label>变化日期<input type="date" {...field('observed')}/></label>
      </>:<b>撤销登记 · {latest?.number}</b>}
      {edit.action!=='withdraw'&&<>
        <label>{harvest?'批准边界':'变化边界'}<textarea rows={4} maxLength={4000} aria-label={harvest?'批准边界':'变化边界'}
          placeholder="每行一组经度、纬度" {...field('coordinates')}/></label>
        <small>WGS84 经纬度 · 3 至 100 个拐点 · 未测量可留空</small>
      </>}
      {harvest&&edit.revision>0&&<label>{edit.action==='withdraw'?'撤销原因':'更正原因'}
        <input required maxLength={300} {...field('reason')}/></label>}
      {edit.action==='register'&&<label className="permit-verify">
        <input type="checkbox" required checked={edit.verified} onChange={e=>setEdit({...edit,verified:e.target.checked})}/>已核对批文原件</label>}
      {edit.revision!==data.revision||edit.version!==task.version||!canEdit?
        <p role="alert">记录已变化，请取消后重新核对。</p>:
        <button className="ia-primary" type="submit">{harvest?edit.action==='withdraw'?'确认撤销':'保存批文':'保存比对'}</button>}
      <button type="button" onClick={()=>{setEdit(null);setError('');}}>取消</button>
    </fieldset></form>}
  </section>;
}
