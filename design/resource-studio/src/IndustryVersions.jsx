import React, {useState} from 'react';
import {stableStringify} from './content-signature';

export function creationTime(value) {
  const stamp = Date.parse(value);
  if (!Number.isFinite(stamp)) return '';
  return new Date(stamp).toLocaleString('zh-CN', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit'
  });
}

export function stepRequirements(step,published=false) {
  if (step.agent!=='人工确认') return [];
  return [
    (published?step.photo_required:step.photoRequired)&&'须上传照片',
    (published?step.independent_review:step.independentReview)&&'独立审核'
  ].filter(Boolean);
}

function flowContent(flow,published) {
  return stableStringify([flow.name,flow.trigger,flow.output,flow.citations||[],
    flow.steps?.map(step => [step.id,step.name,step.agent,
      step.agent==='人工确认' ? step.role?.trim() : '',step.purpose||'',step.output,
      stepRequirements(step,published),step.condition?.trim()||'',step.nextId||'auto',step.elseId||'end',step.citations||[]])]);
}

function scopeChanges(before,after) {
  const added=after.filter(b=>!before.some(a=>a.key===b.key));
  const removed=before.filter(a=>!after.some(b=>b.key===a.key));
  return [added.length&&'新增业务　'+added.map(b=>b.name).join('、'),
          removed.length&&'移除业务　'+removed.map(b=>b.name).join('、')].filter(Boolean);
}

export function ReleaseChanges({target,selected,draft}) {
  const changes=scopeChanges(target.businesses,selected);
  const requirements=[];
  const modified=selected.filter(({key,name,flow})=>{
    const previous=target.businesses.find(b=>b.key===key);
    if(!previous)return false;
    for(const step of flow.steps) {
      const before=previous.steps.find(s=>s.id===step.id);
      const from=before?stepRequirements(before,true).join('、'):'';
      const to=stepRequirements(step).join('、');
      if(from!==to)requirements.push(name+' · '+step.name+'　'+(from||'无额外要求')+' → '+(to||'无额外要求'));
    }
    return flowContent(previous,true)!==flowContent({...flow,name},false);
  });
  const roles=[...new Set([...Object.keys(target.roles),...Object.keys(draft.bindings)])]
    .filter(role=>target.roles[role]?.user_id!==draft.bindings[role]);
  if(modified.length)changes.push('流程调整　'+modified.map(b=>b.name).join('、'));
  changes.push(...requirements);
  if(roles.length)changes.push('岗位调整　'+roles.join('、'));
  if(target.name!==draft.name)changes.push('应用更名　'+target.name+' → '+draft.name);
  if(target.domain!==draft.domain)changes.push('领域调整　'+target.domain+' → '+draft.domain);
  return <div className="industry-changes" aria-live="polite">
    <strong>已有任务按原流程办理，新任务使用发布后的配置。</strong>
    {changes.map((change,i)=><p key={i} className={change.startsWith('移除')?'is-removal':''}>{change}</p>)}
  </div>;
}

export function VersionHistory({history,busy,onRestore,onClose,onRefresh,onStop}) {
  const [choice,choose]=useState(null);
  const current=history.rows.find(version=>version.active);
  const holding=busy==='restore';
  return <section className="industry-versions" aria-label="版本记录">
    <div className="industry-title">
      <h3>{current.name} · 版本记录</h3>
      <div>
        <button type="button" className="industry-link" disabled={!!busy} onClick={onRefresh}>刷新记录</button>
        <button type="button" className="industry-link" disabled={!!busy} onClick={onClose}>返回</button>
      </div>
    </div>
    <div className="industry-version-list">
      {history.rows.map(row=><article key={row.release_id} className={row.active?'is-current':''}>
        <div className="industry-title">
          <strong>第 {row.release_number} 版 {row.active?'· 当前使用':''}</strong>
          {row.active ? null : row.restorable!==false&&choice!==row&&
            <button type="button" className="industry-link" disabled={!!busy}
              onClick={()=>choose(row)}>回退到此版</button>}
        </div>
        <p>{row.name} · {row.domain}　{creationTime(row.created_at)}</p>
        <p>{row.businesses.length} 项业务 · {row.pending_count} 项在办
          {row.restored_from?' · 恢复自第 '+row.restored_from+' 版':''}</p>
        <details><summary>查看业务</summary>
          <ul>{row.businesses.map(item=><li key={item.key}>{item.name}</li>)}</ul>
        </details>
        {choice===row&&<div className="industry-restore">
          <strong>确认恢复第 {row.release_number} 版的配置？</strong>
          {scopeChanges(current.businesses,row.businesses).map(item=><p key={item}>{item}</p>)}
          <p>恢复后将生成新版本。已有任务仍按原流程办理，已撤销的授权不会恢复。</p>
          <div>
            <button type="button" className="industry-link" disabled={!!busy} onClick={()=>choose(null)}>取消</button>
            {holding&&<button type="button" className="industry-link" onClick={onStop}>停止等待</button>}
            <button type="button" className="industry-primary" disabled={!!busy}
              onClick={()=>onRestore(current,row)}>{holding?'正在恢复…':'确认回退'}</button>
          </div>
        </div>}
      </article>)}
    </div>
  </section>;
}
