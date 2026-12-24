import React from 'react';
import './industry-operations.css';

const format=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',
  hourCycle:'h23',hour:'2-digit',minute:'2-digit'});
const stamp=value=>value?format.format(new Date(value)):'';
const elapsed=seconds=>seconds==null?'—':seconds<60?seconds+' 秒':Math.floor(seconds/60)+' 分 '+seconds%60+' 秒';
const source={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像'};
const feedState={unassigned:'请指定使用业务',invalid_metric:'指标缺失或无效',missing:'有效期内无可用数据',paused:'暂未读取',
  picture_review:'留图受限，待复核',picture_limited:'视野受限',
  view_changed:'视野待核',view_unverified:'视野待核',invalid:'授权失效',current:'最近观测'};
const workers={paused:'已暂停',unseen:'等待首次响应',late:'超过 3 分钟未响应',blocked:'需处理',recent:'已响应'};
const taskState={overdue:'签收超时',pending:'待签收',in_progress:'办理中',failed:'办理失败',
  needs_input:'待补资料',queued:'排队中'};
const model={local:'使用本地规则',configured:'已关联云端模型',unavailable:'原模型不可用'};

function Check({warn,title,children,action,label}){
  return <div className={'ia-op-line'+(warn?' attention':'')}>
    <span aria-hidden="true">{warn?'!':'✓'}</span>
    <div><strong>{title}</strong>{children}</div>
    {action&&<button type="button" onClick={action}>{label}</button>}
  </div>;
}

export default function Operations({data,refresh,settings,sources,roles,open}){
  const {staff:s,activity:a,feeds,worker}=data;
  const current=feeds.filter(x=>x.state==='current').length;
  const noSmoke=data.smoke_workflow&&!feeds.some(x=>x.smoke&&x.state==='current');
  const rolesNeed=s.inactive.length>0||(s.people<2&&s.roles>1);
  const approval=s.dispatch&&s.admins<2;
  return <section className="ia-ops" aria-label="运行检查结果">
    <div className="ia-bar"><span>第 {data.release} 版 · {stamp(data.checked_at)} 核对</span>
      <button type="button" onClick={refresh}>重新检查</button></div>
    <Check title={'自动办理 · '+workers[worker]} warn={worker!=='recent'||!data.source_valid||data.model==='unavailable'}
      action={settings} label="办理设置">
      <small>{model[data.model]}{data.heartbeat_at?' · 上次响应 '+stamp(data.heartbeat_at):''}</small>
      {!data.source_valid&&<p>发布资料无法核对，请检查原件和归档状态。</p>}
      {!s.owner_valid&&<p>原授权人已无管理权限，请重新核对办理设置。</p>}
      {worker==='late'&&<p>请联系运维人员检查后台服务。</p>}
      {worker==='paused'&&<p>自动接警和超时升级已暂停，请人工跟进在办任务。</p>}
    </Check>
    <Check title={feeds.length?'现场监测 · '+current+' / '+feeds.length+' 路有近期数据':'现场监测 · 尚未接入'}
      warn={!current||noSmoke||current!==feeds.length} action={sources} label="核对来源">
      {!feeds.length&&<small>未启用监测来源，无法自动发现异常。</small>}
      {!!feeds.length&&noSmoke&&<p>暂无有效的烟雾监测数据。</p>}
      {!!feeds.length&&<details><summary>查看各路数据</summary>
        {feeds.map((f,i)=><small key={i}>{f.subject||'来源不可用'} · {source[f.source]||'其他观测'}
          {f.smoke?' · 烟雾':' · 一般异常'} · {f.picture_issue||feedState[f.state]} {stamp(f.observed_at)}
          {f.businesses?.length?' · '+f.businesses.join('、'):''}</small>)}
      </details>}
    </Check>
    <Check title={'岗位分工 · '+s.roles+' 个岗位，'+s.people+' 个有效账号'} warn={rolesNeed||approval}
      action={roles} label={s.inactive.length?'办理交接':'查看应用'}>
      {!!s.inactive.length&&<p>账号失效，需核对岗位分配。{s.inactive.join('、')}</p>}
      <small>{s.independent?'独立审核 '+s.independent+' 步':'未设置独立审核步骤'}</small>
      {approval&&<p>只有一名管理员。本人申请的调度调整须由另一名管理员审批。</p>}
    </Check>
    <div className="ia-op-section"><strong>近 30 天新建任务</strong><span>{a.created} 件 · 其中已办结 {a.closed} 件</span></div>
    {!!a.smoke_count&&<div className="ia-op-stats">
      <span>烟雾接警 <b>{a.received} / {a.smoke_count}</b></span>
      <span>签收耗时中位数 <b>{elapsed(a.median_seconds)}</b></span>
      <span>发生升级 <b>{a.escalated} 件</b></span>
    </div>}
    <div className="ia-op-section"><strong>当前在办 · {a.open_count} 件</strong>
      {!!a.older_open&&<span>另有旧版 {a.older_open} 件，请从未办结清单查看</span>}
      {a.open_count>a.items.length&&<span>优先显示 {a.items.length} 件</span>}</div>
    {a.items.map(t=><button type="button" className="ia-op-task" key={t.id} onClick={()=>open(t.id)}>
      <span><strong>{t.title}</strong><small>{t.step} · {t.role} · {stamp(t.since)} 起</small></span>
      <b className={['overdue','failed'].includes(t.status)?'ia-op-danger':''}>{taskState[t.status]||'待核对'} ›</b>
    </button>)}
  </section>;
}
