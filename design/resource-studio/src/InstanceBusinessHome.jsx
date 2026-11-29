import React, {useState} from 'react';
import './instance-business-home.css';

const closed = new Set(['workflow_completed', 'workflow_cancelled', 'approval_accepted']);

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

export default function InstanceBusinessHome({instance, release, tasks, tasksReady, loading, statuses, busy, onOpen}) {
  const [selected, setSelected] = useState('');
  const scenes = (release.snapshot?.businesses || []).filter(item => instance.enabled_business_ids?.includes(item.id));
  const scene = scenes.find(item => item.id === selected);
  const activeTasks = tasks.filter(task => task.instance_id === instance.id && !closed.has(task.status) &&
    (!scene || task.business_id === scene.id));
  return <section className="local-model-card instance-business-home" aria-label="业务办理">
    <div>
      <h2>业务场景</h2>
      {scenes.length ? <div className="instance-business-filters">
        <button type="button" aria-pressed={!scene} onClick={() => setSelected('')}>全部场景</button>
        {scenes.map(item => <button type="button" key={item.id} aria-pressed={item.id === scene?.id}
          onClick={() => setSelected(item.id)}>{item.name}</button>)}
      </div> : <p>当前版本尚未启用业务场景。</p>}
      {scene && <BusinessFlow business={scene}/>}
    </div>
    <div>
      <h2>办理中的任务</h2>
      {!tasksReady ? <p role="status">{loading ? '正在读取任务…' : '暂时无法读取办理任务。'}</p> :
        !activeTasks.length ? <p>{tasks.length >= 200 ? '最近读取的任务中没有待办。' : '暂无待办任务。'}</p> :
        <ul className="instance-business-tasks">{activeTasks.map(task => {
          const business = scenes.find(item => item.id === task.business_id);
          const current = task.instance_release_id === release.id &&
            business?.flow?.steps?.find(step => step.id === task.workflow_runtime?.current_step_id);
          return <li key={task.id}><button type="button" disabled={busy} onClick={() => onOpen(task.id)}>
            <strong>{task.title}</strong>
            <span>{[task.business_name, current?.name, statuses[task.status] || '状态待核对'].filter(Boolean).join(' · ')}</span>
          </button></li>;
        })}</ul>}
    </div>
  </section>;
}
