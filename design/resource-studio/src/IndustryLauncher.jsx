import React, {useEffect, useMemo, useRef, useState} from 'react';
import {draftContentSignature} from './DraftContentReview';
import {sameSignature} from './content-signature';
import {destinationLabel} from './HandlingPreview';
import {memberLabel} from './industry-display.mjs';
import {creationTime, ReleaseChanges, VersionHistory, stepRequirements} from './IndustryVersions';
import {acknowledgePublication, pendingPublications, publicationAttempt} from './industry-publication.mjs';
import './industry-launcher.css';

const text = value => typeof value === 'string' ? value.trim() : '';
const validLength = value => text(value) && Array.from(text(value)).length <= 80;

function message(error, fallback) {
  const value = typeof error?.detail==='string' ? error.detail : error?.message;
  return typeof value === 'string' && value.length <= 160 && /[\u4e00-\u9fff]/.test(value)
    && !/[{}<>]/.test(value) ? value : fallback;
}

const human = step=>step.agent==='人工确认';
const roleFor = step=>text(step.role);

export function reviewedFlows(workspace, initialBusiness) {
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
        {stepRequirements(step).length>0&&<strong className="industry-step-rule">{stepRequirements(step).join(' · ')}</strong>}
        {step.output && <p>产出　{step.output}</p>}
        {step.condition?.trim() ? <p>{step.condition} → {destinationLabel(flow.steps,step)}，否则 → {destinationLabel(flow.steps,step,true)}</p>
          :step.nextId && step.nextId!=='auto' && step.nextId!==flow.steps[i+1]?.id && <p>→ {destinationLabel(flow.steps,step)}</p>}
      </li>)}</ol>
    </details>
  </div>;
}

function PublicationReceipts({account,request,busy,onEnter}) {
  const [records, setRecords] = useState([]);
  const [revision, retry] = useState(0);
  useEffect(()=>{
    const controller = new AbortController();
    async function read() {
      let pending;
      try { pending=pendingPublications(account); } catch { return; }
      for (const entry of pending) {
        if (controller.signal.aborted) return;
        let result=null;
        try {
          const reply=await request.current('/industry-apps/receipts/'+entry.id,{signal:controller.signal});
          if (reply?.saved===false || (reply?.saved===true && text(reply.name) && text(reply.id)
            && Number.isInteger(reply.release_number))) result=reply;
        } catch { /* Uncertain outcome. Only an explicit retry may send the original request. */ }
        if (controller.signal.aborted) return;
        setRecords(items=>[...items.filter(item=>item.id!==entry.id),{...entry,result}]);
      }
    }
    read();
    return ()=>controller.abort();
  },[account.workspace_id,account.user_id,request,revision]);
  function dismiss(item) {
    acknowledgePublication(item);
    setRecords(items=>items.filter(other=>other.id!==item.id));
  }
  return records.map(item=>{
    const {result}=item;
    return <div className="industry-receipt" key={item.id} role="status">
      <p>{result?.saved?result.name+' · 第 '+result.release_number+' 版已保存'+
        (result.current?'':'，已有更新版本'):result?'还未查到上次发布结果，可按原选择重试。':'暂时无法核对上次发布结果。'}</p>
      {result?.saved?<button type="button" className="industry-link" disabled={busy}
        onClick={()=>onEnter(result.id)}>进入当前应用</button>:
        <button type="button" className="industry-link" disabled={busy} onClick={()=>retry(r=>r+1)}>重新核对</button>}
      <button type="button" className="industry-link" disabled={busy} onClick={()=>dismiss(item)}>知道了</button>
    </div>;
  });
}

function Launcher({account, workspace, revision, requestJSON, onEnter, onClose, initialBusiness}) {
  const admin = account.role==='admin';
  const dialog = useRef(null), lock = useRef(null), request = useRef(requestJSON);
  const latest = useRef({revision,onEnter});
  request.current = requestJSON;
  latest.current = {revision,onEnter};
  const items = useMemo(() => admin ? reviewedFlows(workspace,initialBusiness) : [],[workspace,initialBusiness,admin]);
  const available = items.filter(item => !item.issue);
  const apps = useDirectory(request,'/industry-apps',true);
  const members = useDirectory(request,'/instances/members',admin && available.some(item=>item.flow.steps.some(human)));
  const [fresh, setFresh] = useState([]);
  const recent = fresh.filter(row=>!apps.rows.some(app=>app.id===row.id&&app.release_number>=row.release_number));
  const rows = [...recent, ...apps.rows.filter(app => !recent.some(newApp => newApp.id===app.id))];
  const [target, setTarget] = useState(null);
  const [history, setHistory] = useState(null);
  const bodyRef = useRef(null);
  useEffect(()=>{
    bodyRef.current.scrollTop=0;
  },[target,history]);
  const draftCache = useRef(new Map());
  const stale = target && rows.some(app=>app.id===target.id&&app.release_number>target.release_number);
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
  // Moving the initially opened business to the top is a display-only choice.
  const selected = available.filter(item => keys.includes(item.key));
  if (target) {
    const order = new Map(target.businesses.map((b,index)=>[b.key,index]));
    selected.sort((a,b)=>(order.get(a.key)??order.size)-(order.get(b.key)??order.size));
  }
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
      target ? '' : Object.hasOwn(saved,role) && saved[role] ? saved[role] : account.user_id;
    return [role,options.some(m => m.id===id) ? id : ''];
  }));
  const draft = {revision,execution:'agents',name:text(name),domain:text(domain),keys:selected.map(item => item.key),bindings,
    ...(target ? {target_id:target.id,base_release_id:target.release_id} : {})};
  const signature = JSON.stringify(draft);
  const alreadyCreated = created?.signature===signature;
  const valid = admin && !stale && Number.isSafeInteger(revision) && revision>0 && validLength(name) && validLength(domain)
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
  function switchPlan(app) {
    // Keep separate copies for different targets. A stale selection must never
    // be applied to an application with the same name or a newer version.
    draftCache.current.set(target?.release_id,{name,domain,keys,chosen});
    const cached=draftCache.current.get(app?.release_id);
    const plan=cached||{
      name:app.name,domain:app.domain,
      keys:app.businesses.filter(b=>available.some(item=>item.key===b.key)).map(b=>b.key),
      chosen:Object.fromEntries(Object.entries(app.roles).map(([role,user])=>[role,user.user_id]))
    };
    setName(plan.name);
    setDomain(plan.domain);
    setKeys(plan.keys);
    setChosen(plan.chosen);
    setTarget(app);
    setHistory(null);
    setError('');
    setShowRoles(false);
    setConsent('');
  }
  async function inspect(app, versions=false) {
    if (lock.current) return;
    const controller = new AbortController();
    lock.current = controller;
    setBusy(versions?'history':'update');
    setError('');
    try {
      const value=await request.current('/industry-apps/'+encodeURIComponent(app.id)+(versions?'/versions':''),
        {signal:controller.signal});
      if (controller.signal.aborted) return;
      if (versions) {
        if(!Array.isArray(value)||value.filter(v=>v.active).length!==1||
          value.some(v=>!v.release_id||!Number.isInteger(v.release_number)||!Array.isArray(v.businesses))) {
          throw Error('版本记录不完整，请刷新重试。');
        }
        setHistory({id:app.id,rows:[...value].sort((a,b)=>b.release_number-a.release_number)});
      } else {
        if (value?.id!==app.id||value.execution!=='agents'||!text(value.release_id)||
            !Number.isInteger(value.release_number)||!Array.isArray(value.businesses)||!value.roles) {
          throw Error('暂时无法核对当前版本，请刷新应用列表。');
        }
        switchPlan(value);
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(message(e,'暂时无法读取应用，请重试。'));
    } finally {
      if (!controller.signal.aborted) { lock.current=null;setBusy(''); }
    }
  }
  function stopWaiting() {
    if (!lock.current) return;
    lock.current.abort();
    lock.current = null;
    setBusy('');
    if (busy==='create'||busy==='restore') {
      setError('已停止等待。服务器可能已经保存，请查看应用列表或用原选择重试。');
      apps.refresh();
    }
  }
  async function submit(existingId,restore=null) {
    if (lock.current) return;
    if (!existingId && !restore && (!valid || consent!==signature || alreadyCreated)) return;
    const controller = new AbortController();
    lock.current = controller;
    setError('');
    setBusy(existingId||(restore?'restore':'create'));
    let id = existingId, attempt;
    try {
      if (!id) {
        // Unknown outcome: retry with the original target, base version and nonce.
        const path=restore?'/industry-apps/'+encodeURIComponent(history.id)+'/restore':'/industry-apps';
        const body=restore?{base_release_id:restore.current.release_id,source_release_id:restore.source.release_id}
          :{...draft,confirm_manual:true};
        try { attempt=await publicationAttempt(account,path,body); }
        catch { throw Error('无法保存发布记录，请允许浏览器使用本地存储后重试。'); }
        if (controller.signal.aborted) return;
        const result = await request.current(path, {
          method:'POST', signal:controller.signal,
          body:JSON.stringify({...body,request_id:attempt.id})
        });
        if (controller.signal.aborted) return;
        const expected=restore?restore.source:draft;
        const identity=restore?history.id:target?.id;
        if (!text(result?.id) || result.name!==expected.name || result.domain!==expected.domain ||
            (identity&&(result.id!==identity||!text(result.release_id)||!Number.isInteger(result.release_number)))) {
          throw Error('保存结果暂时无法核对，请刷新应用列表。');
        }
        id = result.id;
        acknowledgePublication(attempt);
        setBusy(id);
        setHistory(null);
        if (!restore) setCreated({id,signature});
        setFresh(old => [{...result,business_count:result.businesses?.length??selected.length},
          ...old.filter(row => row.id!==id)]);
        if (!restore&&latest.current.revision!==revision) {
          setError('原版本已生成，当前草案已变化。请从应用列表打开已生成的版本。');
          return;
        }
      }
      const opened = await latest.current.onEnter(id);
      if (opened===false) throw Error('应用已保存，请重新进入。');
    } catch (e) {
      if (controller.signal.aborted) return;
      if (!id) {
        if ([400,403,404,409,422].includes(e?.status)) acknowledgePublication(attempt);
        apps.refresh();
      }
      setError(message(e,id?'暂时无法进入，应用仍在列表中。':'尚未确认保存结果。请查看应用列表或重试。'));
    } finally {
      if (!controller.signal.aborted) {lock.current=null;setBusy('');}
    }
  }

  return <dialog className={'industry-launcher'+(admin?'':' industry-list-only')} ref={dialog}
    aria-labelledby="industry-title" onCancel={e=>{e.preventDefault();if(!lock.current)onClose();}}>
    <div className="industry-top"><h2 id="industry-title">业务应用</h2>
      <button type="button" className="industry-close" disabled={!!busy} aria-label="关闭业务应用" onClick={onClose}>×</button>
    </div>
    <div ref={bodyRef} className={'industry-body'+(history||target?' is-editing':'')}>
      <section className="industry-apps" aria-label="已生成应用">
        <div className="industry-title"><h3>已生成应用</h3>
          <button type="button" className="industry-link" onClick={apps.refresh} disabled={apps.loading||!!busy}>刷新列表</button>
        </div>
        {admin&&<PublicationReceipts account={account} request={request} busy={!!busy} onEnter={submit}/>}
        {apps.loading && <p role="status">正在读取应用…</p>}
        {apps.error && <p role="alert">{apps.error}</p>}
        {!apps.loading&&!apps.error&&!rows.length&&<p>{admin?'还没有业务应用。':'当前工作区还没有业务应用，请联系管理员创建。'}</p>}
        {rows.map(app=><div key={app.id} className={'industry-entry'+((history?.id||target?.id)===app.id?' is-selected':'')}>
          <button type="button" className="industry-app" disabled={!!busy} onClick={()=>submit(app.id)}>
            <strong>{app.name}</strong>
            <span>{app.domain} · {app.business_count} 项业务{app.release_number?' · 第 '+app.release_number+' 版':''}</span>
            <b>{busy===app.id?'进入中…':'进入 →'}</b>
            {app.created_at && <time dateTime={app.created_at}>{creationTime(app.created_at)}</time>}
          </button>
          {admin&&app.execution==='agents'&&app.release_id&&<div className="industry-entry-links">
            <button type="button" className="industry-link" disabled={!!busy} onClick={()=>inspect(app)}>更新应用</button>
            <button type="button" className="industry-link" disabled={!!busy} onClick={()=>inspect(app,true)}>版本记录</button>
          </div>}
        </div>)}
      </section>
      {admin&&history&&<VersionHistory key={history.id} history={history} busy={busy}
        onClose={()=>{setHistory(null);setError('');}} onRefresh={()=>inspect(history,true)}
        onRestore={(current,source)=>submit(null,{current,source})} onStop={stopWaiting}/>}
      {admin&&!history&&<section className="industry-builder" aria-label={target?'更新业务应用':'生成业务应用'}>
        {target?<div className="industry-title">
          <h3>更新 {target.name} · 第 {target.release_number} 版</h3>
          <div className="industry-edit-nav">
            <button type="button" className="industry-link" disabled={!!busy} onClick={()=>inspect(target,true)}>版本记录</button>
            <button type="button" className="industry-link" disabled={!!busy} onClick={()=>switchPlan(null)}>返回列表</button>
          </div>
        </div>:<h3>新建业务应用</h3>}
        {stale&&!alreadyCreated&&<div role="alert">已有更新版本，请重新核对。
          <button type="button" className="industry-link" disabled={!!busy} onClick={()=>inspect(target)}>读取最新版本</button>
        </div>}
        <div className="industry-identify">
          <label>应用名称<input required value={name} disabled={!!busy} placeholder="填写应用名称" onChange={e=>edit(()=>setName(e.target.value))}/></label>
          <label>业务领域<input required value={domain} disabled={!!busy} placeholder="填写业务领域" onChange={e=>edit(()=>setDomain(e.target.value))}/></label>
        </div>
        {(text(name).length&&!validLength(name)||text(domain).length&&!validLength(domain)) ?
          <span className="industry-warning">名称和领域分别最多填写 80 个字。</span>:null}
        {target&&<ReleaseChanges target={target} selected={selected} draft={draft}/>}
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
    {(busy==='history'||busy==='update')&&<div className="industry-loading" role="status">正在读取版本…
      <button type="button" className="industry-link" onClick={stopWaiting}>停止等待</button>
    </div>}
    {error&&<p role="alert" className="industry-error">{error}</p>}
    {admin&&!history&&<div className="industry-bottom">
      <label><input type="checkbox" checked={consent===signature} disabled={!!busy||alreadyCreated||!valid}
        onChange={e=>setConsent(e.target.checked?signature:'')}/>
        <span>{target?'已核对业务和岗位变更':roles.length?'已确认岗位分配':'已确认办理方式'}</span></label>
      {busy==='create'&&<button type="button" className="industry-link" onClick={stopWaiting}>停止等待</button>}
      <button type="button" className="industry-primary" disabled={!!busy||(!alreadyCreated&&(!valid||consent!==signature))}
        onClick={()=>submit(alreadyCreated?created.id:null)}>
        {busy==='create'?'正在发布…':alreadyCreated?'进入已生成应用':target?'发布新版本':'生成业务应用'}
      </button>
    </div>}
  </dialog>;
}

export default function IndustryLauncher(props) {
  const {workspace_id,user_id,role}=props.account;
  return <Launcher key={JSON.stringify([workspace_id,user_id,role])} {...props}/>;
}
