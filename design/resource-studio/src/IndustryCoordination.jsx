import React, {useState} from 'react';

const sources={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像',field:'现场核查'};
const conclusions={alarm:'发现异常',clear:'未见异常',unknown:'无法核实'};
const scenarios={normal:'正常执行',grounded:'无法起飞',lost_link:'飞行中失联',low_battery:'电量不足'};

export function Findings({values}){
  const entries=Object.entries(values||{});
  return entries.length?<small className="ia-findings">演练 · {entries.map(([key,v])=>sources[key]+' · '+conclusions[v]).join('　')}</small>:null;
}

export function FindingEditor({coord,draft,patch}){
  if(!['observe','field'].includes(coord?.stage))return null;
  const field=coord.stage==='field';
  const choose=(key,value)=>{
    const findings={...draft.findings};
    if(value)findings[key]=value;else delete findings[key];
    patch({findings});
  };
  return <div className="ia-finding-editor">
    <small>{field?'现场反馈 · 演练':'演练观测 · 选填有记录的来源，公开画面不参与判断'}</small>
    <div>{(field?['field']:['camera','sensor','satellite']).map(k=><label key={k}>{sources[k]}
      <select aria-label={sources[k]+'结果'} value={draft.findings?.[k]||''} onChange={e=>choose(k,e.target.value)}>
        <option value="">请选择</option>
        {Object.entries(conclusions).map(([value,text])=><option key={value} value={value}>{text}</option>)}
      </select>
    </label>)}</div>
    {!field&&<button type="button" onClick={()=>patch({findings:{camera:'unknown',sensor:'unknown',satellite:'unknown'}})}>均无法核实</button>}
  </div>;
}

export function readyToSubmit(coord,draft){
  if(!coord)return true;
  if(coord.stage==='dispatch'&&coord.flight&&coord.flight.status!=='ended')return false;
  return !['observe','field'].includes(coord.stage)||!!Object.keys(draft.findings||{}).length;
}

function Flight({flight,run,active,dirty,locked}){
  const [scenario,select]=useState('normal');
  if(!flight&&!active)return null;
  const status=flight?.status;
  return <div className="ia-flight">
    <b>无人机模拟{flight?' · '+scenarios[flight.scenario]:'（可选）'}</b>
    {flight?<><small>模拟机库至观察点 {flight.plan.distance_m} 米 · 观察 {flight.plan.observation_seconds} 秒 · 预计往返 {flight.plan.duration_seconds} 秒</small>
      <p className={['lost_link','grounded','low_battery'].includes(status)?'ia-warn':''}>{flight.message}</p>
      {flight.observation&&<small>{flight.observation}</small>}
      <details><summary>飞行记录（{flight.history.length}）</summary>
        {flight.history.map(r=><p key={r.action}><small>{new Date(r.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} · {r.username}</small>{r.message}</p>)}
      </details></>:<small>使用虚拟航线，不连接设备。无论是否模拟，都需人员到场核实。</small>}
    {active&&status!=='ended'&&<>
      {dirty&&<small>请先保存左侧草稿，再操作模拟任务。</small>}
      <fieldset disabled={locked||dirty}>
        {!flight?<><select aria-label="飞行模拟情形" value={scenario} onChange={e=>select(e.target.value)}>
          {Object.entries(scenarios).map(([key,text])=><option key={key} value={key}>{text}</option>)}
        </select><button onClick={()=>run('plan',scenario)}>生成模拟计划</button></>:<>
          {status==='planned'&&<><button onClick={()=>run('finish')}>取消计划</button><button className="ia-primary" onClick={()=>run('start')}>确认模拟起飞</button></>}
          {['flying','lost_link','low_battery'].includes(status)&&<button onClick={()=>run('return')}>{status==='lost_link'?'模拟预设返航':'模拟返航'}</button>}
          {['returning','grounded'].includes(status)&&<button onClick={()=>run('finish')}>{status==='grounded'?'结束模拟，转人工核查':'模拟落地并结束'}</button>}
        </>}
      </fieldset>
    </>}
  </div>;
}

export function Coordination({task,locked,dirty,run,patch,draft}){
  const c=task.coordination;
  if(!c||c.stage==='intake')return null;
  const actor=task.can_handle&&task.status==='in_progress';
  const scheduling=c.stage==='dispatch';
  const adopt=()=>{
    if(!draft.note)patch({note:c.suggestion});
    else patch({note:draft.note+'\n'+c.suggestion});
  };
  return <aside className="ia-card ia-coordination">
    <div className="ia-bar"><h3>{scheduling?'人员与无人机协同':c.advice?'综合研判':'多源核查'}</h3><small>演练</small></div>
    {!scheduling&&<p>{c.inventory}</p>}
    {c.advice&&<p className="ia-route">{c.advice}</p>}
    {actor&&c.suggestion&&!draft.note.includes(c.suggestion)&&<button disabled={locked||draft.note.length+c.suggestion.length+1>5000}
      onClick={adopt}>{draft.note?'追加至草稿':'填入草稿'}</button>}
    {scheduling?<Flight {...{flight:c.flight,run,active:actor,dirty,locked}}/>:c.flight&&
      <details><summary>无人机模拟 · {scenarios[c.flight.scenario]}</summary><Flight flight={c.flight}/></details>}
  </aside>;
}
