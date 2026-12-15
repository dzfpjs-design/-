import React, {useEffect, useMemo, useRef, useState} from 'react';
import {draftContentSignature} from './DraftContentReview';
import {sameSignature} from './content-signature';
import {destinationLabel} from './HandlingPreview';
import {memberLabel} from './industry-display.mjs';
import './industry-launcher.css';

const text = value => typeof value === 'string' ? value.trim() : '';
const validLength = value => text(value) && Array.from(text(value)).length <= 80;

function message(error, fallback) {
  const value = error?.message;
  return typeof value === 'string' && value.length <= 160 && /[\u4e00-\u9fff]/.test(value)
    && !/[{}<>]/.test(value) ? value : fallback;
}

function creationTime(value) {
  const stamp = Date.parse(value);
  if (!Number.isFinite(stamp)) return '';
  return new Date(stamp).toLocaleString('zh-CN', {
    timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit'
  });
}

const human = step=>step.agent==='人工确认';
const roleFor = step=>text(step.role);

function reviewedFlows(workspace, initialBusiness) {
  const active = Array.isArray(workspace.businesses)
    ? new Set(workspace.businesses.map(b => typeof b === 'string' ? b : b?.name)) : null;
  const items = [];
  for (const [name, flow] of Object.entries(workspace.flows || {})) {
    const review = flow?.candidateContentReview;
    if ((active && !active.has(name)) || !text(flow?.candidateKey) || !review || review.business !== name
        || !text(review.signature) || !Array.isArray(flow.steps) || !flow.steps.length
        || !sameSignature(review.signature, draftContentSignature(workspace, flow, name))) continue;
    const unresolved = [flow,...flow.steps].some(step => step.candidateUnresolvedSources?.length);
    const issue = unresolved ? '需先核对原文依据' :
      flow.steps.some(step => human(step)&&!roleFor(step)) ? '需先填写人工岗位' : '';
    const item = {name, flow, key: flow.candidateKey, issue};
    if (name === initialBusiness) items.unshift(item);
    else items.push(item);
  }
  return items;
}

// Failures in the member directory must not prevent reopening an existing app.
function useDirectory(request, path, enabled) {
  const [state, set] = useState({rows:[], loading:enabled, error:''});
  const [reload, refresh] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const {signal} = controller;
    set(old => ({...old, loading:true, error:''}));
    (async () => {
      try {
        const rows = await request.current(path, {signal});
        if (!Array.isArray(rows) || rows.some(row => !text(row?.id) || !text(row.name))) {
          throw Error('列表不完整，请重新读取。');
        }
        if (!signal.aborted) set({rows, loading:false, error:''});
      } catch (e) {
        if (!signal.aborted) set(old => ({...old, loading:false, error:message(e,'暂时无法读取，请重试。')}));
      }
    })();
    return () => controller.abort();
  }, [request,path,enabled,reload]);
  return {...state, refresh:() => refresh(n => n+1)};
}

function FlowChoice({item, checked, disabled, onChange}) {
  const {name, flow, issue} = item;
  return <div className={'industry-choice'+(checked?' is-picked':'')}>
    <label><input type="checkbox" checked={checked} disabled={disabled||!!issue} onChange={onChange}/>{name}</label>
    {issue && <span className="industry-warning">{issue}</span>}
    <details>
      <summary style={{overflow:'hidden',whiteSpace:'nowrap',textOverflow:'ellipsis'}}>
        {flow.steps.length} 个步骤 · {text(flow.output)||'查看办理流程'}
      </summary>
      {flow.output && <p>业务成果　{flow.output}</p>}
      {flow.trigger && <p>启动条件　{flow.trigger}</p>}
      <ol>{flow.steps.map((step,i) => <li key={step.id || i}>
        <strong>{text(step.name)||'待填写步骤'}</strong>
        <p>{human(step) ? roleFor(step) : step.agent}</p>
        {step.output && <p>产出　{step.output}</p>}
        {step.condition?.trim() ? <p>{step.condition} → {destinationLabel(flow.steps,step)}，否则 → {destinationLabel(flow.steps,step,true)}</p>
          :step.nextId && step.nextId!=='auto' && step.nextId!==flow.steps[i+1]?.id && <p>→ {destinationLabel(flow.steps,step)}</p>}
      </li>)}</ol>
    </details>
  </div>;
}

function Launcher({account, workspace, revision, requestJSON, onEnter, onClose, initialBusiness}) {
  const admin = account.role==='admin';
  const dialog = useRef(null), lock = useRef(null), request = useRef(requestJSON);
  const latest = useRef({revision,onEnter}), attempts = useRef(new Map());
  request.current = requestJSON;
  latest.current = {revision,onEnter};
  const items = useMemo(() => admin ? reviewedFlows(workspace,initialBusiness) : [],[workspace,initialBusiness,admin]);
  const available = items.filter(item => !item.issue);
  const apps = useDirectory(request,'/industry-apps',true);
  const members = useDirectory(request,'/instances/members',admin && available.some(item=>item.flow.steps.some(human)));
  const [fresh, setFresh] = useState([]);
  const rows = [...fresh, ...apps.rows.filter(app => !fresh.some(newApp => newApp.id===app.id))];
  const [name, setName] = useState(() => text(workspace.instanceProfile?.name));
  const [domain, setDomain] = useState(() => text(workspace.instanceProfile?.domain));
  const [keys, setKeys] = useState(() => {
    const initial = available.find(item => item.name===initialBusiness) || (available.length===1 ? available[0] : null);
    return initial ? [initial.key] : [];
  });
  const [compact, setCompact] = useState(false);
  const [showRoles, setShowRoles] = useState(false);
  useEffect(() => {
    const size = window.matchMedia?.('(max-width:640px)');
    if (!size) return;
    const resize = () => setCompact(size.matches);
    resize();
    size.addEventListener('change', resize);
    return () => size.removeEventListener('change', resize);
  }, []);
  const [chosen, setChosen] = useState({});
  const [consent, setConsent] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [created, setCreated] = useState(null);
  const selected = available.filter(item => keys.includes(item.key));
  const steps=selected.flatMap(item=>item.flow.steps);
  const agents=[...new Set(steps.filter(step=>!human(step)).map(step=>step.agent))];
  const roles=[...new Set(steps.filter(human).map(roleFor))];
  const options = members.rows.filter(member => ['admin','operator'].includes(member.role));
  const choices = options.map(member => <option key={member.id} value={member.id}>
    {memberLabel(member, account, options)}
  </option>);
  const saved = workspace.instanceRoleBindings || {};
  const bindings = Object.fromEntries(roles.map(role => {
    const id = Object.hasOwn(chosen,role) ? chosen[role] :
      Object.hasOwn(saved,role) && saved[role] ? saved[role] : account.user_id;
    return [role,options.some(m => m.id===id) ? id : ''];
  }));
  const draft = {revision,execution:'agents',name:text(name),domain:text(domain),keys:selected.map(item => item.key),bindings};
  const signature = JSON.stringify(draft);
  const alreadyCreated = created?.signature===signature;
  const valid = admin && Number.isSafeInteger(revision) && revision>0 && validLength(name) && validLength(domain)
    && selected.length>0 && selected.length<=20
    && (!roles.length || (!members.error && !members.loading && roles.every(role => !!bindings[role])));

  useEffect(() => {
    const el = dialog.current;
    const previous = document.activeElement;
    if (typeof el.showModal==='function') el.showModal();
    else el.setAttribute('open','');
    return () => {
      lock.current?.abort();
      el.close?.();
      if (previous?.isConnected) previous.focus();
    };
  },[]);

  function edit(change) {
    setError('');
    setConsent('');
    change();
  }
  function assignAll(event) {
    const id = event.target.value;
    if (!options.some(member => member.id===id)) return;
    edit(() => setChosen(old => ({...old,...Object.fromEntries(roles.map(role => [role,id]))})));
  }
  function stopWaiting() {
    if (!lock.current || busy!=='create') return;
    lock.current.abort();
    lock.current = null;
    setBusy('');
    setError('已停止等待。服务器可能已经保存，请查看应用列表或用原选择重试。');
    apps.refresh();
  }
  async function submit(existingId) {
    if (lock.current) return;
    if (!existingId && (!valid || consent!==signature || alreadyCreated)) return;
    const controller = new AbortController();
    lock.current = controller;
    setError('');
    setBusy(existingId||'create');
    let id = existingId;
    try {
      if (!id) {
        // Unknown network outcome: keep the same intent and nonce until the
        // server confirms it. A changed selection is a distinct request.
        if (!attempts.current.has(signature)) attempts.current.set(signature, crypto.randomUUID());
        const result = await request.current('/industry-apps', {
          method:'POST', signal:controller.signal,
          body:JSON.stringify({...draft,request_id:attempts.current.get(signature),confirm_manual:true})
        });
        if (controller.signal.aborted) return;
        if (!text(result?.id) || result.name!==draft.name || result.domain!==draft.domain) {
          throw Error('创建结果暂时无法核对，请刷新应用列表。');
        }
        id = result.id;
        setBusy(id);
        setCreated({id,signature});
        setFresh(old => [{...result,business_count:selected.length},...old.filter(row => row.id!==id)]);
        if (latest.current.revision!==revision) {
          setError('原版本已生成，当前草案已变化。请从应用列表打开已生成的版本。');
          return;
        }
      }
      const opened = await latest.current.onEnter(id);
      if (opened===false) throw Error('应用已保存，请重新进入。');
    } catch (e) {
      if (controller.signal.aborted) return;
      if (!id) apps.refresh();
      setError(message(e,id?'暂时无法进入，应用仍在列表中。':'尚未确认创建结果。请查看应用列表或重试。'));
    } finally {
      if (!controller.signal.aborted) {lock.current=null;setBusy('');}
    }
  }

  return <dialog className={'industry-launcher'+(admin?'':' industry-list-only')} ref={dialog}
    aria-labelledby="industry-title" onCancel={e=>{e.preventDefault();if(!lock.current)onClose();}}>
    <div className="industry-top"><h2 id="industry-title">业务应用</h2>
      <button type="button" className="industry-close" disabled={!!busy} aria-label="关闭业务应用" onClick={onClose}>×</button>
    </div>
    <div className="industry-body">
      <section className="industry-apps" aria-label="已生成应用">
        <div className="industry-title"><h3>已生成应用</h3>
          <button type="button" className="industry-link" onClick={apps.refresh} disabled={apps.loading||!!busy}>刷新列表</button>
        </div>
        {apps.loading && <p role="status">正在读取应用…</p>}
        {apps.error && <p role="alert">{apps.error}</p>}
        {!apps.loading&&!apps.error&&!rows.length&&<p>{admin?'还没有业务应用。':'当前工作区还没有业务应用，请联系管理员创建。'}</p>}
        {rows.map(app=><button type="button" key={app.id} className="industry-app"
          disabled={!!busy} onClick={()=>submit(app.id)}>
          <strong>{app.name}</strong>
          <span>{app.domain} · {app.business_count} 项业务{app.execution==='agents'?' · 智能体协作':''}</span>
          <b>{busy===app.id?'进入中…':'进入 →'}</b>
          {app.created_at && <time dateTime={app.created_at}>{creationTime(app.created_at)}</time>}
        </button>)}
      </section>
      {admin&&<section className="industry-builder" aria-label="生成业务应用">
        <h3>新建业务应用</h3>
        <div className="industry-identify">
          <label>应用名称<input required value={name} disabled={!!busy} placeholder="填写应用名称" onChange={e=>edit(()=>setName(e.target.value))}/></label>
          <label>业务领域<input required value={domain} disabled={!!busy} placeholder="填写业务领域" onChange={e=>edit(()=>setDomain(e.target.value))}/></label>
        </div>
        {(text(name).length&&!validLength(name)||text(domain).length&&!validLength(domain)) ?
          <span className="industry-warning">名称和领域分别最多填写 80 个字。</span>:null}
        {compact && <div className="industry-title" role="group" aria-label="配置内容">
          {[`已选业务 ${selected.length}`,`岗位分配 ${roles.length}`].map((label,i)=>{
            const active = showRoles === Boolean(i);
            return <button key={i} type="button" className="industry-link" aria-pressed={active}
              style={{flex:1,fontWeight:active?600:400,borderBottom:'2px solid '+(active?'currentColor':'transparent')}}
              onClick={()=>setShowRoles(Boolean(i))}>{label}</button>;
          })}
        </div>}
        <div className="industry-plan">
          <section aria-label="已核对的业务" hidden={compact&&showRoles}>
            <div className="industry-title"><h3>已核对业务 {!compact&&<small>已选 {selected.length} 项</small>}</h3>
              {available.length>1&&<button type="button" className="industry-link" disabled={!!busy}
                onClick={()=>edit(()=>setKeys(selected.length===available.length?[]:available.map(item=>item.key)))}>
                {selected.length===available.length?'取消全选':'全选'}</button>}
            </div>
            {!items.length && <p>还没有已核对的业务，请先在业务与流程中确认草案内容。</p>}
            {selected.length>20&&<p role="alert">一次最多选择 20 项业务。</p>}
            {items.map(item=><FlowChoice key={item.name} item={item} checked={keys.includes(item.key)} disabled={!!busy}
              onChange={()=>edit(()=>setKeys(old=>old.includes(item.key)?old.filter(k=>k!==item.key):[...old,item.key]))}/>)}
          </section>
          <section aria-label="岗位分配" hidden={compact&&!showRoles}>
            <div className="industry-title">
              <h3>{compact?'办理人员':'岗位分配'} {!compact&&<small>{roles.length} 个岗位</small>}</h3>
              {roles.length>1 && options.length>1 && !members.error && !members.loading &&
                <select className="industry-link" aria-label="统一分配所选业务的岗位" value="" disabled={!!busy}
                  onChange={assignAll} style={{maxWidth:'46%'}}>
                  <option value="" disabled>统一分配</option>
                  {choices}
                </select>}
            </div>
            {agents.length>0&&<div className="industry-auto" aria-label="自动办理">
              {agents.map(agent=><span key={agent}>{agent} · {steps.filter(step=>step.agent===agent).length} 步</span>)}
            </div>}
            {!selected.length ? <p>请选择业务</p> :
             !roles.length ? <p>无需分配人工岗位</p> :
             members.loading ? <p role="status">正在读取工作区成员…</p> :
             members.error || !options.length ? <div><p role="alert">{members.error||'暂无可分配的工作区成员。'}</p>
              <button type="button" className="industry-link" onClick={members.refresh}>重新读取成员</button></div> :
             roles.map(role=><label className="industry-binding" key={role}><span>{role}</span>
               <select aria-label={role} value={bindings[role]} disabled={!!busy}
                 onChange={e=>edit(()=>setChosen({...chosen,[role]:e.target.value}))}>
                 <option value="">请选择人员</option>
                 {choices}
               </select>
             </label>)}
          </section>
        </div>
      </section>}
    </div>
    {error&&<p role="alert" className="industry-error">{error}</p>}
    {admin&&<div className="industry-bottom">
      <label><input type="checkbox" checked={consent===signature} disabled={!!busy||alreadyCreated||!valid}
        onChange={e=>setConsent(e.target.checked?signature:'')}/>
        <span>{roles.length?'已确认岗位分配':'已确认办理方式'}</span></label>
      {busy==='create'&&<button type="button" className="industry-link" onClick={stopWaiting}>停止等待</button>}
      <button type="button" className="industry-primary" disabled={!!busy||(!alreadyCreated&&(!valid||consent!==signature))}
        onClick={()=>submit(alreadyCreated?created.id:null)}>
        {busy==='create'?'正在生成…':alreadyCreated?'进入已生成应用':'生成业务应用'}
      </button>
    </div>}
  </dialog>;
}

export default function IndustryLauncher(props) {
  const {workspace_id,user_id,role}=props.account;
  return <Launcher key={JSON.stringify([workspace_id,user_id,role])} {...props}/>;
}
