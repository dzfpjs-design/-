import React, {useEffect, useRef, useState} from 'react';
import './instance-business-home.css';

const pageSize = 5;

function destination(steps, index, id) {
  if (id === 'end') return '结束';
  if (!id || id === 'auto') return steps[index + 1]?.name || '结束';
  return steps.find(step => step.id === id)?.name || '待核对';
}

function BusinessFlow({business}) {
  const flow = business.flow || {}, steps = flow.steps || [];
  return <div className="instance-business-flow">
    <h3>{business.name}</h3>
    {flow.trigger && <p>启动条件　{flow.trigger}</p>}
    {flow.output && <p>办理成果　{flow.output}</p>}
    {steps.length ? <ol>{steps.map((step, i) =>
      <li key={step.id || i}>
        <strong>{step.name}</strong>
        {(step.role || step.agent) && <span>负责　{step.role || step.agent}</span>}
        {step.output && <span>产出　{step.output}</span>}
        {step.condition ? <span>{step.condition}　满足 → {destination(steps, i, step.nextId)}，
          否则 → {destination(steps, i, step.elseId || 'end')}</span> :
          step.nextId && step.nextId !== 'auto' && <span>下一步　{destination(steps, i, step.nextId)}</span>}
      </li>)}</ol> : <p>当前版本尚未提供流程步骤。</p>}
  </div>;
}

function validPage(value, instanceId, releaseId, businessId, offset) {
  return value?.instance_id === instanceId && value.release_id === releaseId &&
    value.business_id === businessId && value.offset === offset && typeof value.has_more === 'boolean' &&
    Array.isArray(value.items) && value.items.length <= pageSize && value.items.every(item =>
      item?.instance_id === instanceId && typeof item.id === 'string' && item.id &&
      (!businessId || item.business_id === businessId) && typeof item.title === 'string' &&
      Array.isArray(item.stages) && item.stages.every(stage => typeof stage?.name === 'string' &&
        (!stage.role || typeof stage.role === 'string')));
}

// History refreshes in the parent every few seconds. Keep the current page in place
// during a background read, never across a change of account, release, filter or page.
function TaskInbox({instanceId, releaseId, businessId, tasks, tasksReady, loading, statuses, busy, onOpen, readOpenTasks}) {
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState(null);
  const [retry, setRetry] = useState(0);
  const requester = useRef(readOpenTasks);
  requester.current = readOpenTasks;
  const refresh = useRef(null);
  const visible = useRef(null);
  const page = tasksReady && result?.offset === offset ? result : null;
  visible.current = page;

  useEffect(() => {
    if (!tasksReady) { setResult(null); return; }
    let active = true, pending = false, rerun = false;
    const controller = new AbortController();
    const params = new URLSearchParams({offset: String(offset), limit: String(pageSize)});
    if (businessId) params.set('business_id', businessId);
    const route = '/workspace/instances/' + encodeURIComponent(instanceId) + '/open-tasks?' + params;
    async function read() {
      if (pending) { rerun = true; return; }
      pending = true;
      try {
        const value = await requester.current(route, {signal: controller.signal});
        if (!active) return;
        if (!validPage(value, instanceId, releaseId, businessId, offset)) {
          setResult({offset, error: '业务版本或待办清单已变化，请重新读取。'});
        } else if (offset && !value.items.length) {
          setOffset(0);
        } else {
          setResult(value);
        }
      } catch {
        if (active) setResult({offset, error: '暂时无法读取待办任务。'});
      } finally {
        pending = false;
        if (active && rerun) { rerun = false; void read(); }
      }
    }
    // The parent also polls the latest 200 historical rows. Query promptly on a
    // change and periodically even when an older item changes outside that set.
    let lastHistory, lastRead = 0;
    refresh.current = (history, acting) => {
      if (acting) { lastRead = 0; return; }
      const revision = JSON.stringify(history.map(t => [t.id, t.version, t.status]));
      if (lastHistory === revision && Date.now() - lastRead < 15000) return;
      lastHistory = revision;
      lastRead = Date.now();
      void read();
    };
    return () => {
      active = false;
      controller.abort();
      refresh.current = null;
      visible.current = null;
    };
  }, [instanceId, releaseId, businessId, offset, tasksReady, retry]);

  useEffect(() => {
    refresh.current?.(tasks, busy);
  }, [instanceId, releaseId, businessId, offset, tasksReady, retry, tasks, busy]);

  function reload() {
    setResult(null);
    setRetry(n => n + 1);
  }

  if (!tasksReady) return <p role="status">{loading ? '正在读取任务…' : '暂时无法读取办理任务。'}</p>;
  if (!page) return <p role="status">正在读取任务…</p>;
  if (page.error) return <p role="alert">{page.error} <button type="button" onClick={reload}>重试</button></p>;
  if (!page.items.length) return <p role="status">{businessId ? '该场景暂无待办任务。' : '暂无待办任务。'}</p>;
  return <>
    <ul className="instance-business-tasks">{page.items.map(item => {
      const level = ['','预警线索','较急线索','紧急线索'][item.signal_rank];
      const step = item.stages.map(s => [s.name, s.role].filter(Boolean).join(' · ')).join('，');
      const due = item.deadline && /(Z|[+-]\d\d:\d\d)$/.test(item.deadline) ? new Date(item.deadline) : null;
      const check = () => !!visible.current?.items?.some(row => row.id === item.id &&
        row.instance_id === instanceId && row.instance_release_id === item.instance_release_id);
      return <li key={item.id}><button type="button" disabled={busy} onClick={() => onOpen(item.id, check)}>
        <strong>{level && <b className={'signal-rank signal-rank-' + item.signal_rank}>{level}</b>}{item.title}</strong>
        <span>{[item.business_name, step, statuses[item.status] || '状态待核对'].filter(Boolean).join(' · ')}</span>
        {due && Number.isFinite(+due) && <time dateTime={item.deadline}>目标截止　{due.toLocaleString('zh-CN', {
          timeZone:'Asia/Shanghai', month:'numeric', day:'numeric', year:'numeric', hour:'2-digit', minute:'2-digit'
        })}</time>}
      </button></li>;
    })}</ul>
    {(offset > 0 || page.has_more) && <div className="inbox-pages">
      <button type="button" disabled={!offset || busy} onClick={() => setOffset(offset - pageSize)}>上一页</button>
      <span aria-live="polite">第 {offset / pageSize + 1} 页</span>
      <button type="button" disabled={!page.has_more || busy} onClick={() => setOffset(offset + pageSize)}>下一页</button>
    </div>}
  </>;
}

export default function InstanceBusinessHome({instance, release, tasks, tasksReady, loading, statuses, busy, onOpen, readOpenTasks}) {
  const [selected, setSelected] = useState('');
  const scenes = (release.snapshot?.businesses || []).filter(item => instance.enabled_business_ids?.includes(item.id));
  const scene = scenes.find(item => item.id === selected);
  return <section className="local-model-card instance-business-home" aria-label="业务办理">
    <div>
      <h2>业务场景</h2>
      {scenes.length ? <div className="instance-business-filters">
        <button type="button" aria-pressed={!scene} onClick={() => setSelected('')}>全部场景</button>
        {scenes.map(item => <button type="button" key={item.id} aria-pressed={item.id === scene?.id}
          onClick={() => setSelected(item.id)}>{item.name}</button>)}
      </div> : <p>当前版本尚未启用业务场景。</p>}
      {scene && <details key={scene.id}><summary>查看办理流程</summary><BusinessFlow business={scene}/></details>}
    </div>
    <div>
      <h2>办理中的任务</h2>
      <TaskInbox key={JSON.stringify([instance.id, release.id, scene?.id])} instanceId={instance.id}
        releaseId={release.id} businessId={scene?.id || null}
        {...{tasks, tasksReady, loading, statuses, busy, onOpen, readOpenTasks}}/>
    </div>
  </section>;
}
