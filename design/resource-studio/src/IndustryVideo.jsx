import React,{useState,useEffect,useRef} from 'react';
import './industry-video.css';
import IndustryVideoReview from './IndustryVideoReview';
import {WatchFocus} from './IndustrySmokeFocus';

const time=s=>new Date(s).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const receivedTime=s=>new Date(s).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',
  day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const pct=n=>Math.round(n*1000)/10+'%';
const pictureProblem={dark:'画面过暗，地面难以辨认',glare:'强光下地面难以辨认',
  lower:'清晰细节集中在画面下部',limited:'画面细节不足',unknown:'画面质量待核实'};

function saveProblem(action,error){
  const task={check:'复查',start:'开启值守',stop:'停止值守'}[action];
  if(error?.status===401)return '登录已过期，请重新登录。';
  if(error?.status===403)return '没有操作权限，请核对机位授权。';
  if(error?.status===404)return '找不到此机位，请刷新状态。';
  if(error?.status===409){
    if(action==='check'&&['已安排复查，请稍候。','正在读取画面，请稍候。','复查间隔未到，请稍候。'].includes(error.message))return error.message;
    return '值守状态已变化，请核对后重试。';
  }
  if(error?.status===422)return '机位设置不完整，请核对视频通道与授权。';
  return task+'请求未能确认，请核对状态后重试。';
}

function useRecheckRemaining(row,checking){
  const [,tick]=useState(0);
  const wait=checking?0:Math.max(0,(row.retryAt||0)-performance.now());
  const seconds=Math.ceil(wait/1000);
  useEffect(()=>{
    if(!wait)return;
    const timer=setTimeout(()=>tick(n=>n+1),Math.ceil(wait-(seconds-1)*1000)+1);
    return ()=>clearTimeout(timer);
  },[wait,seconds]);
  return seconds;
}

const coverageRate=day=>{
  if(!day.elapsed_ms)return '等待统计';
  const points=Math.floor(day.clear_ms*10000/day.elapsed_ms);
  return !points&&day.clear_ms?'<0.01%':points/100+'%';
};
function duration(ms){
  if(ms>0&&ms<1000)return '不足 1 秒';
  const seconds=Math.floor(ms/1000),minutes=Math.floor(seconds/60),hours=Math.floor(minutes/60);
  return (hours?hours+' 时 ':'')+(minutes?minutes%60+' 分 ':'')+seconds%60+' 秒';
}
const spans=[['elapsed_ms','值守时长'],['clear_ms','可分析'],['limited_ms','视野受限'],
  ['frozen_ms','画面停滞'],['unverified_ms','未核实'],['gap_ms','未覆盖']];

const coverageReasons={
  view_changed:'原视野丢失',transition:'视野变化待确认',checking:'正在比对画面',unconfirmed:'缺少稳定参照',
  analysis:'画面分析中断',stale:'画面时间异常',adjacent:'补查画面',untimed:'缺少视频时间',
  cut:'视频不连续',clock:'视频时间偏差过大',legacy:'无历史明细'
};

function CoverageReasons({day}){
  if(!day.unverified_ms)return null;
  const items=Object.entries(day.reasons||{}).filter(([key,value])=>coverageReasons[key]&&value>0)
    .sort((a,b)=>b[1]-a[1]);
  if(!items.length)return <small>未核实时段暂无明细</small>;
  return <details className="iv-coverage-reasons">
    <summary>未核实原因<span>{coverageReasons[items[0][0]]}</span></summary>
    <ul>{items.map(([key,value])=><li key={key}>
      <span>{coverageReasons[key]}</span><strong>{duration(value)}</strong>
    </li>)}</ul>
  </details>;
}

function CoverageDays({days,asOf,closed,combined}){
  const [date,pick]=useState('');
  const selected=days.find(day=>day.date===date)||days[0];
  return <>
    <div className="iv-coverage-head"><strong>{selected.date} · {combined&&!selected.elapsed_ms?'未值守':coverageRate(selected)}</strong>
      <span>{combined?'共 '+selected.periods+' 段 · 北京时间':closed?'过往值守 · 北京时间':'北京时间 · 更新于 '+time(asOf)}</span></div>
    {combined&&<div className="iv-period-pause"><span>两次值守之间停用</span><strong>{duration(selected.pause_ms)}</strong></div>}
    <dl>{spans.map(([key,name])=><div key={key}><dt>{name}</dt><dd>{duration(selected[key])}</dd></div>)}</dl>
    <CoverageReasons key={selected.date} day={selected}/>
    {days.length>1&&<div className="iv-coverage-list" role="group" aria-label="按日查看画面覆盖">
      {days.map(day=><button type="button" key={day.date} aria-pressed={day===selected} onClick={()=>pick(day.date)}>
        <span>{day.date}</span>
        <span className="iv-coverage-track" aria-hidden="true">
          <span style={{width:(day.elapsed_ms?day.clear_ms/day.elapsed_ms*100:0)+'%'}}/>
        </span>
        <span>{combined&&!day.elapsed_ms?'未值守':coverageRate(day)}</span>
      </button>)}
    </div>}
  </>;
}

function CoveragePeriods({coverage}){
  const [start,select]=useState('');
  const previous=coverage.previous||[];
  const closed=previous.find(entry=>entry.since===start);
  const combined=start==='daily'&&!!coverage.daily?.length;
  const period=closed||coverage;
  useEffect(()=>{if(start&&!closed&&!combined)select('');},[start,closed,combined]);
  return <>
    {!!previous.length&&<label className="iv-period">值守时段
      <select value={combined?'daily':closed?.since||''} onChange={e=>select(e.target.value)}>
        <option value="">本次值守 · {receivedTime(coverage.since)} 开始</option>
        {previous.map((entry,i)=><option key={entry.since} value={entry.since}>
          {i?'前 '+(i+1)+' 次':'上次值守'} · {receivedTime(entry.as_of)} 停止
        </option>)}
        {!!coverage.daily?.length&&<option value="daily">已列时段 · 按日合计</option>}
      </select>
    </label>}
    {closed&&<div className="iv-period-pause">
      <span>{receivedTime(closed.since)} 至 {receivedTime(closed.as_of)}</span>
      <strong>停用至下次开启 · {duration(closed.pause_after_ms)}</strong>
    </div>}
    {coverage.previous_incomplete&&<small className="iv-period-note">部分过往时段无法查看</small>}
    <CoverageDays key={combined?'daily':period.since} days={combined?coverage.daily:period.days}
      asOf={period.as_of} closed={!!closed} combined={combined}/>
  </>;
}

function Coverage({coverage,open,toggle,busy,stale,retry}){
  if(!coverage?.today)return <small>今日画面覆盖 · 暂无记录</small>;
  return <div className="iv-coverage">
    <button type="button" className="iv-coverage-toggle" onClick={toggle}
      aria-expanded={open} disabled={busy||(!open&&stale)}>
      <span>今日画面覆盖（本次值守） <strong>{stale?'待更新':coverageRate(coverage.today)}</strong></span>
      <span>{open?'收起':'按日查看'}</span>
    </button>
    {open&&<section aria-label="画面覆盖明细">
      {stale||coverage.days?.length===0?<p>暂时无法读取明细<button type="button" disabled={busy} onClick={retry}>重试</button></p>:
        !coverage.days?<p role="status">正在读取明细…</p>:
        <CoveragePeriods coverage={coverage}/>}
    </section>}
  </div>;
}

function Camera({row,save,choose,stale,busy,ready,url,Photo,requestFile,requestJSON,setBusy,checkError,openTask,
  coverageOpen,toggleCoverage,retryCoverage}){
  const [chosen,select]=useState(null),[pending,ask]=useState(null);
  const [streamChannel,stream]=useState(null);
  const [connectionFor,connect]=useState(null);
  const [keepFor,keep]=useState(null),[dutyFor,share]=useState(null);
  const {active,current,latest,frame,supplement}=row;
  const selected=row.channels.find(c=>c.id===(active?row.channel_id:chosen??row.channel_id));
  const continuous=active?row.continuous:!!selected&&selected.id===streamChannel;
  const checking=row.requested||row.recheck?.state==='pending';
  const retryCheck=!checking&&(row.recheck?.state==='failed'||(!row.recheck&&!!checkError));
  const cooldown=useRecheckRemaining(row,checking);
  const reading=checking||(row.reading&&!row.streaming);
  const segmentSeconds=Math.min(60,(active?row:selected)?.continuous_seconds??60);
  const canStream=!!selected?.continuous_consent&&segmentSeconds>0;
  const extended=selected?.keep_open;
  const connectionKey=!active&&continuous&&canStream&&extended?.seconds===900&&extended.continuous_consent
    ?JSON.stringify([row.grant_id,row.grant_version,selected.id,extended.seconds,
        extended.continuous_consent,extended.history_consent,extended.duty_consent]):null;
  const keepOpen=active?row.keep_open:!!connectionKey&&connectionFor===connectionKey;
  const option=keepOpen?extended:selected;
  const seconds=keepOpen?(active?row.continuous_seconds:extended.seconds):segmentSeconds;
  const actual=active&&current&&!stale&&row.streaming?row.connection_seconds:null;
  const retainBefore=!!(continuous&&option?.history_consent&&keepFor===option.history_consent);
  const dutyBefore=!!(retainBefore&&option.duty_consent&&option.duty_consent===dutyFor);
  const consent=dutyBefore?option.duty_consent:retainBefore?option.history_consent:
    continuous?option?.continuous_consent:selected?.monitoring_consent;
  const canStart=!stale&&ready&&selected&&consent&&(!continuous||canStream);
  // Never confirm a changed channel, duration or authorization after a refresh.
  const confirmation=JSON.stringify([active,row.channel_id,row.version,row.grant_version,row.subject,
    selected?.id,selected?.gateway,selected?.name,continuous,keepOpen,seconds,retainBefore,dutyBefore,consent]);
  const asking=pending===confirmation;
  useEffect(()=>{if(!asking)ask(null);},[asking]);
  useEffect(()=>{if(active||!canStream)stream(null);},[active,canStream]);
  useEffect(()=>{if(!connectionKey||connectionFor!==connectionKey)connect(null);},[connectionFor,connectionKey]);
  useEffect(()=>{if(active||!continuous||!retainBefore)keep(null);},[active,continuous,retainBefore]);
  useEffect(()=>{if(active||!dutyBefore)share(null);},[active,dutyBefore]);
  const missing=!!row.signal_lost_since||latest?.signal_status==='missing';
  const currentImage=!missing&&!row.issue&&!stale&&!row.overdue&&frame&&latest?.signal&&frame.signal===latest.signal;
  const selectedProblem=pictureProblem[latest?.selected_picture_issue];
  const lastProblem=pictureProblem[latest?.last_picture_issue];
  const earlierAlarm=currentImage&&latest.alarm&&latest.at!==row.last_received&&(selectedProblem||lastProblem);
  const frameLabel=frame&&(earlierAlarm?'报警画面':currentImage?'值守画面':frame.alarm?'上次报警画面':'上次留图');
  const limited=latest?.visibility==='limited'||(!!lastProblem&&latest.last_picture_issue!=='unknown');
  const unclear=latest?.last_picture_issue==='unknown'||(!lastProblem&&latest?.visibility==='unknown');
  const returning=!missing&&latest?.signal_status==='returning';
  const changed=latest?.view_changed;
  const stillChanged=changed&&latest.last_view_changed;
  const lostAt=row.signal_lost_since||latest?.signal_since;
  const since=lostAt&&new Date(lostAt).toLocaleString('zh-CN',
    {timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  const lower=latest?.lower_detail_only&&latest.last_picture_issue===undefined&&!missing&&!returning&&!changed;
  const fault=latest?.camera_fault;
  const viewCheck=latest?.view_check;
  const uncertain=['unconfirmed','transition','failed'].includes(viewCheck);
  const signalDetail=missing?since+' 起画面中断，请检查视频源或调看其他机位。':
    returning?'等待下一帧确认恢复。':
    fault==='frozen'?'画面可能冻结，请检查连接或调看其他机位。':
    fault==='stale'?'画面时间异常，请检查视频源。':'';
  const areaDetail=!active||!current||stale?'':row.area_check==='reconnecting'?
    '请将镜头转回原监测区域，或调看其他机位。':row.area_check==='reset'?
    '无法比对原视野。请核对镜头方向，停止值守后重新开启。':'';
  const pictureTime=row.overdue||row.issue||stale?'上次':earlierAlarm?'最新':'';
  const pictureAction=latest?.alarm&&latest.reason?.includes('调看其他机位')?'。':'，请调看其他机位。';
  const viewDetail=stillChanged?'视野变化，请调看其他机位。':
    changed?'部分画面无法确认原监测区域，请核对现场。':
    lastProblem?pictureTime+lastProblem+pictureAction:
    selectedProblem?(latest.alarm?'报警时':'留图时')+selectedProblem+'，请复核。':
    lower?'清晰细节集中在画面下部，请调看其他机位。':
    limited?'画面细节不足，请调看其他机位。':unclear?'画面质量检查失败，请复查。':
    latest?.visibility==='partial'?'部分画面细节不足。':
    viewCheck==='transition'?'请核对摄像头是否仍对准原监测区域。':
    viewCheck==='failed'?'连续画面对比暂不可用，请核对单帧画面。':
    uncertain?'暂时无法确认画面来自同一区域，请调看其他机位。':'';
  const detail=signalDetail||areaDetail||viewDetail;
  const priorAreaAlarm=areaDetail&&!signalDetail&&!row.issue&&!row.overdue&&frame?.alarm&&
    (frame.view_changed||frame.view_unverified);
  const status=stale?'状态待更新':!active?'未开启':!current?'待核对':missing?'信号中断':row.overdue?'画面未更新':
    row.issue?'等候重试':returning?'恢复确认中':stillChanged&&!areaDetail?'视野待核':
    fault==='frozen'?'疑似冻结':fault==='stale'?'画面时间异常':
    areaDetail?'视野待核':changed?'视野曾变化':limited?'视野受限':unclear?'画面待核':lower||latest?.visibility==='partial'?'视野部分受限':
    uncertain?'视野待核':viewCheck==='checking'?'正在确认视野':
      row.streaming?'正在取流':row.reading?'正在分析':continuous?'等待读取':!latest?'等待画面':'值守中';
  const act=async action=>{
    if((stale&&action==='check')||(action==='start'&&(!asking||!canStart)))return false;
    const ok=await save({grant_id:row.grant_id,grant_version:row.grant_version,version:row.version,
      action,...(action==='start'?{channel_id:selected.id,monitoring_consent:consent,
        ...(continuous?{continuous:true}:{}),...(keepOpen?{keep_open:true}:{}),
        ...(retainBefore?{retain_before:true}:{}),
        ...(dutyBefore?{duty_before:true}:{})}:{})});
    if(ok)ask(null);
    return ok;
  };
  return <article className="iv-camera" tabIndex={-1} id={'iv-row-'+row.grant_id}>
    <div className="ia-bar"><strong>{row.subject} · {row.name}</strong>
      <b className={!stale&&current&&!row.issue&&!row.overdue&&!detail?'iv-ok':''}>{status}</b></div>
    <div className="iv-meta">{active&&selected&&<span>{selected.name}</span>}
      {active&&<span>{!continuous?'按需轮询':!keepOpen?'连续值守 · 每段最长 '+seconds+' 秒':
        actual&&actual<seconds?'连续值守 · 正在分段读取（本次 '+actual+' 秒）':
        '连续值守 · '+(actual?'保持连接':'已选保持连接')+' · 每次最长 '+seconds/60+' 分钟'}</span>}
      {row.retain_before&&<span>报警前留图{row.duty_before?' · 可在处置时查看':''}</span>}
      <span>烟雾告警线 {pct(row.threshold)}</span><span>{row.has_view?'已登记视野':'未登记视野，无法按位置补查'}</span></div>
    {row.choose_channel&&<div className="ia-actions"><button disabled={busy||stale} onClick={()=>choose(row.grant_id)}>选择视频通道</button></div>}
    {!active&&!row.choose_channel&&(row.channels.length?<div className="iv-setup"><label>视频通道
      <select disabled={busy||asking} value={selected?.id||''} onChange={e=>{select(e.target.value);stream(null);}}>
        <option value="">选择对应机位</option>
        {row.channels.map(c=><option key={c.id} value={c.id}>{c.gateway} · {c.name}</option>)}
      </select></label>
      <fieldset disabled={busy||asking||!selected}>
        <legend>值守方式</legend>
        <div className="iv-modes">
          <label><input type="radio" name={'mode-'+row.grant_id} value="poll"
            checked={!continuous} onChange={()=>stream(null)}/>按需轮询</label>
          <label><input type="radio" name={'mode-'+row.grant_id} value="continuous"
            disabled={!canStream} checked={!!continuous} onChange={()=>stream(selected.id)}/>连续值守</label>
        </div>
      </fieldset>
      {connectionKey&&<div className="iv-modes" style={{flexBasis:'100%',alignItems:'center',gap:'6px 12px'}}>
        <label><input type="checkbox" checked={keepOpen} disabled={busy||asking}
          aria-describedby={asking?undefined:'iv-connection-'+row.grant_id}
          style={{width:16,height:16,minHeight:0,margin:0,padding:0,accentColor:'#1257ae'}}
          onChange={e=>{connect(e.target.checked?connectionKey:null);keep(null);share(null);}}/>保持连接</label>
        {!asking&&<span className="iv-meta" id={'iv-connection-'+row.grant_id}>每次最长 {extended.seconds/60} 分钟，可随时停止值守</span>}
      </div>}
      {continuous&&option?.history_consent&&<label className="iv-prior">
        <input type="checkbox" checked={retainBefore} disabled={busy||asking}
          onChange={e=>keep(e.target.checked?option.history_consent:null)}/>
        保留报警前画面（每次最多 8 张）</label>}
      {retainBefore&&option.duty_consent&&<label className="iv-prior iv-duty-before">
        <input type="checkbox" checked={dutyBefore} disabled={busy||asking}
          onChange={e=>share(e.target.checked?option.duty_consent:null)}/>
        允许当前负责人和管理员在处置时查看报警前画面</label>}
      {selected&&!canStream&&<small>该机位仅支持按需轮询。</small>}
    </div>:<p>{row.all_in_use?'已授权的通道均在值守，请先停止原机位值守或授权新通道。':'请先在视频网关授权可用通道。'}</p>)}
    {active&&!current&&<p className="ia-warn">授权或办理设置已变化，请停止后重新核对。</p>}
    {current&&!stale&&(missing||areaDetail)&&!latest&&<p role="alert">{detail}</p>}
    {current&&!stale&&row.overdue?<p role="alert">
      {row.issue&&<>{row.issue}。<br/></>}
      {row.last_received?'最近画面 '+receivedTime(row.last_received):'尚无新画面'}，
      {reading?'请调看其他机位。':'请立即复查或调看其他机位。'}</p>:
      row.issue&&!(retryCheck&&!checkError&&row.issue===row.recheck?.reason)&&<p className="ia-warn">
        {(!missing||!latest||latest.alarm||row.issue!=='未收到现场画面')&&row.issue}
        {!stale&&!row.reading&&' '+time(row.due)+' 后重试'}</p>}
    {row.window_error&&<p className="ia-warn">报警前画面保存失败，请检查存储。</p>}
    {row.window_full&&<p className="ia-warn">报警前画面暂存已满，旧图到期后自动恢复。报警照常发送。</p>}
    {latest&&<div className="iv-result" data-routine={!latest.alarm&&!detail&&!latest.quality&&!latest.processor_issue&&!latest.degraded}>
      {frame&&Photo&&(currentImage||priorAreaAlarm||(!detail&&(!latest.alarm||frame.alarm)))&&<div className={changed||uncertain||areaDetail?'iv-area-check':undefined}><Photo key={frame.signal}
        url={url+'/'+row.grant_id+'/frame/'+frame.signal}
        renderPreview={props=><WatchFocus key={props.src} {...props} box={frame.focus} caption={frameLabel+' '+receivedTime(frame.at)}/>}
        requestFile={requestFile} label={earlierAlarm?'报警画面':currentImage?'值守画面':'上次留图'}/>{(!changed||!currentImage)&&
          <small>{frameLabel} {time(frame.at)}</small>}</div>}
      <div><strong className={latest.alarm?'iv-alarm':''}>
        {((row.overdue||stale||row.issue||missing)&&(!missing||latest.alarm))&&'上次结果 · '}{latest.alarm?'疑似烟雾 · '+pct(latest.score):missing?'未收到现场画面':returning?'已收到画面':
          (areaDetail&&!signalDetail)||changed?'请核对监测区域':limited?'无法看清监测区域':
          unclear?'请核对监控画面':latest.review_revision||['weak','persistent','broad'].includes(latest.category)?'画面有疑点':
          uncertain?'请复核当前画面':viewCheck==='checking'?'已收到画面':'未达告警线 · '+pct(latest.score)}</strong>
        {(!missing||latest.alarm)&&<small>{time(latest.at)} · {latest.count} 帧</small>}
        {detail&&<p className="ia-warn">{detail}</p>}
        {earlierAlarm&&selectedProblem&&lastProblem&&selectedProblem!==lastProblem&&
          <small>报警时{selectedProblem}</small>}
        {latest.reason!==detail&&(!areaDetail||latest.reason!==viewDetail)&&!changed&&!lower&&(latest.alarm||(!missing&&!returning&&!uncertain&&
          ((!limited&&!viewCheck)||latest.category!=='insufficient')))&&<p>{latest.reason}</p>}
        {latest.processor_issue&&<small>{latest.processor_issue}</small>}
        {latest.duplicate&&<small>画面重复，已保留原记录</small>}
        {!missing&&latest.quality&&(!fault||latest.quality!==latest.fault_reason)&&latest.quality!==latest.reason&&latest.quality!==detail&&<small>{latest.quality}</small>}
        {latest.degraded&&<small>辅助识别暂不可用</small>}
      </div></div>}
    {supplement&&<div className="iv-view">
      <span>{time(supplement.at)} · {supplement.duplicate?'画面重复，待重新补查':'已补查原区域'}</span>
      {current&&openTask&&supplement.task_id&&<button type="button" disabled={busy||stale}
        onClick={()=>openTask(supplement.task_id)}>查看原事件</button>}
    </div>}
    {asking&&<p>{active?<>停止值守、抽查和本机学习，保留复核记录。{row.retain_before&&'同时清除暂存的报警前画面。'}</>:
      <>授权“{selected.name}”为{row.subject}{continuous?'连续值守':'按需轮询'}，保存核查画面并上报告警。
        {continuous&&'值守期间保留原视野特征，用于重连后核对监测区域，停止值守时清除。'}
        {retainBefore&&'每次报警另存最多 8 张报警前画面，保留 7 天，每个机位最多 64 MB。停止值守时清除。'}
        {dutyBefore&&'处置期间，当前负责人和管理员可查看该次报警前画面。'}
        {keepOpen?<small className="iv-limit">保持连接，每次最长 {seconds/60} 分钟。通道繁忙时分段读取，可随时停止值守。</small>:
          continuous&&<small className="iv-limit">按有效授权分段取流，每段最长 {seconds} 秒。达到频次上限、处于冷却期或通道繁忙时可能暂停。</small>}</>}</p>}
    <div className="ia-actions">
      {asking?<><button disabled={busy} onClick={()=>ask(null)}>取消</button>
        <button className="ia-primary" disabled={busy||(!active&&!canStart)} onClick={()=>act(active?'stop':'start')}>
          {active?'确认停止':'确认开启'}</button></>:active?
        <><button disabled={busy} onClick={()=>ask(confirmation)}>停止值守</button>
          {current&&!retryCheck&&<button disabled={stale||busy||reading||!!cooldown} onClick={()=>act('check')}>
            {checking?'复查已安排':cooldown?cooldown+' 秒后可复查':'立即复查'}</button>}</>:
        <button disabled={busy||!canStart} className="ia-primary" onClick={()=>ask(confirmation)}>开启值守</button>}
    </div>
    {active&&current&&continuous&&<Coverage coverage={row.coverage} open={coverageOpen}
      toggle={toggleCoverage} busy={busy} stale={stale} retry={retryCoverage}/>}
    {current&&<IndustryVideoReview key={row.review_activation} {...{row,url,requestJSON,requestFile,Photo,busy,setBusy,reading:reading||stale||!!cooldown,checkError,cooldown,retryCheck,openTask}}
      check={()=>act('check')}/>}
  </article>;
}

export default function IndustryVideo({base,requestJSON,Photo,requestFile,busy,setBusy,sources,settings,openTask}){
  const [info,set]=useState(null),[error,warn]=useState(''),[retry,refresh]=useState(0),[note,say]=useState('');
  const [failure,fail]=useState(null);
  const [channelFor,choose]=useState('');
  const [expanded,expand]=useState(null);
  const stopped=useRef('');
  const [updated,mark]=useState(null);
  const [query,search]=useState('');
  const [offset,move]=useState(0);
  const stale=!!(info&&error);
  const items=info?.rows||[],large=items.length>12;
  const matching=large&&query.trim()?items.filter(row=>{
    const device=row.channels.find(c=>c.id===row.channel_id);
    return [row.subject,row.name,device?.name,device?.gateway].filter(Boolean)
      .some(v=>v.toLowerCase().includes(query.trim().toLowerCase()));
  }):items;
  const issues=items.filter(r=>r.active&&(!r.current||r.issue||r.overdue||r.pending_hints||r.pending_detail||
    r.window_error||r.latest?.alarm||r.latest?.view_changed||r.latest?.camera_fault||
    ['unconfirmed','transition','failed'].includes(r.latest?.view_check)||
    ['missing','returning'].includes(r.latest?.signal_status)||
    ['limited','unknown','partial'].includes(r.latest?.visibility)));
  const size=12,count=Math.ceil(matching.length/size),page=Math.min(offset,Math.max(count-1,0));
  const visible=matching.slice(page*size,(page+1)*size);
  const coverageKey=row=>JSON.stringify([base,row.grant_id,row.grant_version,row.channel_id,row.review_scope,row.coverage?.since]);
  const coverageFor=expanded&&visible.find(row=>row.active&&row.current&&row.continuous&&row.coverage?.today&&
    coverageKey(row)===expanded)?.grant_id;
  function showCoverage(key){
    expand(key);
    set(prev=>prev&&({...prev,rows:prev.rows.map(row=>{
      if(!row.coverage)return row;
      const coverage={...row.coverage};
      delete coverage.days;
      delete coverage.previous;
      delete coverage.daily;
      delete coverage.previous_incomplete;
      return {...row,coverage};
    })}));
  }
  useEffect(()=>{if(expanded&&!coverageFor)showCoverage(null);},[expanded,coverageFor]);
  function locate(id){
    const index=items.findIndex(row=>row.grant_id===id);
    if(index<0)return;
    search('');move(Math.floor(index/size));
    requestAnimationFrame(()=>document.getElementById('iv-row-'+id)?.focus());
  }
  const generation=useRef(0),url=base+'/video-watch';
  useEffect(()=>{
    const n=++generation.current;
    let timer,deadline,readController;
    const api=url+'?compact=true'+(channelFor?'&select_for='+encodeURIComponent(channelFor):'')+
      (coverageFor?'&coverage_for='+encodeURIComponent(coverageFor):'');
    const read=async()=>{
      if(n!==generation.current)return;
      const ctrl=new AbortController();
      readController=ctrl;
      deadline=setTimeout(()=>ctrl.abort(),12000);
      try{
        const result=await requestJSON(api,{cache:'no-store',signal:ctrl.signal});
        if(n===generation.current){
          const received=performance.now();
          set({...result,rows:result.rows.map(row=>({...row,retryAt:received+(row.recheck_wait_ms||0)}))});
          warn('');mark(Date.now());
          if(stopped.current){
            const id=stopped.current;
            stopped.current='';
            const index=result.rows.findIndex(r=>r.grant_id===id);
            if(index>=0){
              search('');move(Math.floor(index/size));
              requestAnimationFrame(()=>document.getElementById('iv-row-'+id)?.focus());
            }
          }
          fail(previous=>{
            if(!previous)return null;
            const row=result.rows.find(item=>item.grant_id===previous.id);
            if(previous.action==='check'){
              if(previous.text==='复查间隔未到，请稍候。')return null;
              return row?.current&&!row.requested&&row.recheck?.at===previous.at?previous:null;
            }
            return row&&row.active===(previous.action==='start')?null:previous;
          });
          if(result.rows.some(r=>r.active))timer=setTimeout(read,5000);
        }
      }catch(e){
        if(n===generation.current){
          if([401,403,404,409].includes(e?.status)){
            stopped.current='';set(null);fail(null);say('');
            warn(e.status===401?'登录已过期，请重新登录。':'值守权限或机位已变化，请刷新状态。');
            return;
          }
          warn('值守状态更新失败，正在重试');
          timer=setTimeout(read,5000);
        }
      }
      finally{clearTimeout(deadline);}
    };
    read();
    return ()=>{generation.current++;clearTimeout(timer);clearTimeout(deadline);readController?.abort();};
  },[url,requestJSON,retry,channelFor,coverageFor]);
  async function save(body){
    generation.current++;setBusy(true);say('');fail(null);
    try{
      await requestJSON(url,{method:'PUT',body:JSON.stringify(body)});
      if(body.action==='check'){
        set(prev=>({...prev,rows:prev.rows.map(row=>row.grant_id===body.grant_id?
          {...row,requested:true,recheck:null}:row)}));
      }else{
        if(body.action==='stop'){
          if(large){stopped.current=body.grant_id;choose(body.grant_id);}
          set(prev=>({...prev,rows:prev.rows.filter(row=>row.grant_id!==body.grant_id)}));
        }
        say(body.action==='start'?'已开启值守':'已停止值守');
      }
      return true;
    }catch(e){
      if([401,403,404].includes(e?.status)){
        set(null);warn(saveProblem(body.action,e));
        return false;
      }
      const row=info.rows.find(item=>item.grant_id===body.grant_id);
      fail({id:body.grant_id,action:body.action,at:row?.recheck?.at,text:saveProblem(body.action,e)});
      return false;
    }finally{refresh(v=>v+1);setBusy(false);}
  }
  return <section className="iv-watch">
    <div className="ia-bar"><h3>烟雾监测</h3><button disabled={busy} onClick={()=>{say('');refresh(v=>v+1);}}>刷新状态</button></div>
    {error&&<p role="alert">{error}{stale&&updated?' · 上次更新 '+time(updated):''}</p>}
    {failure&&failure.action!=='check'&&<p role="alert">{failure.text}</p>}
    {note&&<small role="status">{note}</small>}
    {!info&&!error&&<p role="status">正在读取机位…</p>}
    {info&&(!info.rows.length?<div className="ia-empty">
      <p>请添加摄像头来源，选择烟雾概率和对应的监测对象。</p>
      <button disabled={busy} onClick={sources}>设置监测来源</button></div>:<>
      {!info.enabled&&<button disabled={busy} onClick={settings}>去开启智能体办理</button>}
      {!info.ready&&<p className="ia-warn">本地烟雾识别服务未就绪</p>}
      {large&&<div className="iv-fleet">
        <input type="search" aria-label="查找机位" placeholder="查找监测对象、机位或通道" value={query}
          disabled={busy} onChange={e=>{search(e.target.value);move(0);}}/>
        {!stale&&!!issues.length&&<select aria-label="定位需关注机位" value="" disabled={busy} onChange={e=>locate(e.target.value)}>
          <option value="">需关注 {issues.length} 路</option>
          {issues.map(r=><option key={r.grant_id} value={r.grant_id}>{r.wide_hint?'大范围疑点 · ':''}{r.subject} · {r.channels[0]?.name||r.name}</option>)}
        </select>}
        <div className="iv-pages">
          <span role="status">{matching.length?matching.length+' 路'+(count>1?' · 第 '+(page+1)+' / '+count+' 页':''):'未找到机位'}</span>
          {count>1&&<><button disabled={busy||!page} onClick={()=>move(page-1)}>上一页</button>
            <button disabled={busy||page+1>=count} onClick={()=>move(page+1)}>下一页</button></>}
        </div>
      </div>}
      {visible.map(row=><Camera key={row.grant_id+':'+(row.review_scope||row.version)} ready={info.ready&&info.enabled}
        coverageOpen={coverageFor===row.grant_id} retryCoverage={()=>refresh(v=>v+1)}
        toggleCoverage={()=>showCoverage(coverageFor===row.grant_id?null:coverageKey(row))}
        checkError={failure?.action==='check'&&failure.id===row.grant_id?failure.text:''}
        {...{row,stale,choose,busy,save,url,Photo,requestFile,requestJSON,setBusy,openTask}}/>)}
    </>)}
  </section>;
}
