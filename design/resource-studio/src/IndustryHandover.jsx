import React,{useState} from 'react';
import {memberLabel,safePerson} from './industry-display.mjs';

const stamp=at=>new Date(at).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
});

export default function IndustryHandover({url,data,requestJSON,busy,setBusy,refresh,onVerified}){
  const {duties,members,blockers,recent}=data;
  const [role,select]=useState(duties[0]?.role),[to,pick]=useState('');
  const [reason,edit]=useState(''),[pending,review]=useState(null),[error,warn]=useState('');
  const duty=duties.find(d=>d.role===role),person=members.find(m=>m.id===to);
  const name=m=>memberLabel(m,{user_id:data.actor},members);
  const who=safePerson(duty?.name);
  const blocked=!!blockers.length;
  function check(){
    if(!duty||!person||blocked||busy||!reason.trim())return;
    warn('');
    review({request_id:crypto.randomUUID(),role,to,reason:reason.trim(),token:duty.token});
  }
  async function submit(){
    if(!pending||busy||blocked)return;
    setBusy(true);warn('');
    try{
      const result=await requestJSON(url,{method:'POST',body:JSON.stringify(pending)});
      const latest=await requestJSON(url,{cache:'no-store'});
      if(!result.saved||!latest.recent.some(row=>row.request_id===pending.request_id))throw Error();
      onVerified(latest,role+'已交给'+name(person)+(result.reopened?'，'+result.reopened+' 件需重新签收。':'。'));
    }catch(e){
      if([403,409,422].includes(e.status)){
        review(null);
        warn(e.status===403?'当前账号无法交接岗位。':typeof e.detail==='string'?e.detail:
          e.status===409?'岗位或在办任务已变动，请刷新后重新核对。':'请核对接手人和交接原因。');
      }else warn('暂时无法核对交接结果，请重试或刷新查看交接记录。');
    }finally{setBusy(false);}
  }
  return <>
    <div className="ia-bar"><strong>{duty?duties.length+' 个岗位待交接':'暂无待交接的岗位'}</strong>
      <button disabled={busy} onClick={refresh}>刷新</button></div>
    {error&&<p role="alert">{error}</p>}
    {duty&&<fieldset className="ia-grant" disabled={busy}>
      {pending?<strong>{role}{who&&' · '+who} → {name(person)}</strong>:
        <label>待交接岗位<select aria-label="待交接岗位" value={role}
          onChange={e=>{select(e.target.value);pick('');edit('');warn('');}}>
          {duties.map(d=><option key={d.role} value={d.role}>{d.role}{safePerson(d.name)&&' · '+safePerson(d.name)}</option>)}
        </select></label>}
      <div><b>当前办理 {duty.open} 件</b> · 需重新签收 {duty.accepted} 件
        <small>涉及第 {duty.versions.join('、')} 版</small>
        {!!duty.open&&<details><summary>查看任务{duty.open>duty.tasks.length?'（前 '+duty.tasks.length+' 件）':''}</summary>
          {duty.tasks.map((title,i)=><small key={i}>{title}</small>)}</details>}</div>
      {blocked?<p role="alert">请先停用{blockers.join('、')}，交接后再核对授权。</p>:
        pending?<>
          <span>交接原因 · {pending.reason}</span>
          <small>接手人将负责该岗位的在办和后续任务。已签署的记录保留原签名。</small>
          <div className="ia-actions">
            <button onClick={()=>{review(null);warn('');}}>返回修改</button>
            <button className="ia-primary" onClick={submit}>确认交接</button>
          </div>
        </>:<>
          <label>接手人<select aria-label="接手人" value={to} onChange={e=>pick(e.target.value)}>
            <option value="">请选择</option>
            {members.map(m=><option key={m.id} value={m.id}>{name(m)}</option>)}
          </select></label>
          <label>交接原因<textarea rows={2} maxLength={300} value={reason} onChange={e=>edit(e.target.value)}/></label>
          <div className="ia-actions"><button className="ia-primary" disabled={!person||!reason.trim()} onClick={check}>核对交接</button></div>
        </>}
    </fieldset>}
    {!!recent.length&&<section className="ia-grant" aria-label="最近交接">
      <strong>最近交接</strong>
      {recent.map(row=><details key={row.request_id}>
        <summary>{row.role} · {safePerson(row.after)||'已交接'} · {stamp(row.at)}</summary>
        <small>{safePerson(row.before)||'原办理人'} → {safePerson(row.after)||'接手人'} · {safePerson(row.approver)||'管理员'}办理</small>
        <p>{row.reason}</p>
      </details>)}
    </section>}
  </>;
}
