import React,{useState,useEffect,useRef} from 'react';
import './industry-video.css';
import IndustryVideoReview from './IndustryVideoReview';
import {WatchFocus} from './IndustrySmokeFocus';

const time=s=>new Date(s).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const pct=n=>Math.round(n*1000)/10+'%';

function Camera({row,save,busy,ready,url,Photo,requestFile,requestJSON,setBusy}){
  const [chosen,select]=useState(null),[pending,ask]=useState(null);
  const [streamChannel,stream]=useState(null);
  const [keepFor,keep]=useState(null);
  const {active,current,latest,frame,supplement}=row;
  const selected=row.channels.find(c=>c.id===(active?row.channel_id:chosen??row.channel_id));
  const continuous=active?row.continuous:!!selected&&selected.id===streamChannel;
  const seconds=Math.min(60,(active?row:selected)?.continuous_seconds??60);
  const canStream=!!selected?.continuous_consent&&seconds>0;
  const retainBefore=!!(continuous&&selected?.history_consent&&keepFor===selected.history_consent);
  const consent=retainBefore?selected.history_consent:continuous?selected?.continuous_consent:selected?.monitoring_consent;
  const canStart=ready&&selected&&consent&&(!continuous||canStream);
  // Never confirm a changed channel, duration or authorization after a refresh.
  const confirmation=JSON.stringify([active,row.channel_id,row.version,row.grant_version,
    selected?.id,selected?.name,continuous,seconds,consent]);
  const asking=pending===confirmation;
  useEffect(()=>{if(!asking)ask(null);},[asking]);
  useEffect(()=>{if(active||!canStream)stream(null);},[active,canStream]);
  useEffect(()=>{if(active||!continuous||!retainBefore)keep(null);},[active,continuous,retainBefore]);
  const currentImage=frame&&latest?.signal&&frame.signal===latest.signal;
  const limited=latest?.visibility==='limited';
  const unclear=latest?.visibility==='unknown';
  const missing=latest?.signal_status==='missing';
  const returning=latest?.signal_status==='returning';
  const changed=latest?.view_changed;
  const stillChanged=changed&&latest.last_view_changed;
  const since=latest?.signal_since&&new Date(latest.signal_since).toLocaleString('zh-CN',
    {timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
  const detail=missing?since+' 起画面中断，请检查视频源或调看其他机位。':
    returning?'等待下一帧确认恢复。':
    stillChanged?'视野变化，请调看其他机位。':
    changed?'部分画面无法确认原监测区域，请核对现场。':
    limited?'画面细节不足，请调看其他机位。':unclear?'画面质量检查失败，请复查。':
    latest?.visibility==='partial'?'部分画面细节不足。':'';
  const status=!active?'未开启':!current?'待核对':row.overdue?'值守中断':
    row.issue?'等候重试':missing?'信号中断':returning?'恢复确认中':stillChanged?'视野待核':
    changed?'视野曾变化':limited?'视野受限':unclear?'画面待核':detail?'视野部分受限':
      row.streaming?'正在取流':row.reading?'正在分析':continuous?'等待读取':!latest?'等待画面':'值守中';
  const act=async action=>{
    if(action==='start'&&(!asking||!canStart))return false;
    const ok=await save({grant_id:row.grant_id,grant_version:row.grant_version,version:row.version,
      action,...(action==='start'?{channel_id:selected.id,monitoring_consent:consent,
        ...(continuous?{continuous:true}:{}),...(retainBefore?{retain_before:true}:{})}:{})});
    if(ok)ask(null);
    return ok;
  };
  return <article className="iv-camera">
    <div className="ia-bar"><strong>{row.subject} · {row.name}</strong>
      <b className={current&&!row.issue&&!row.overdue&&!detail?'iv-ok':''}>{status}</b></div>
    <div className="iv-meta">{active&&selected&&<span>{selected.name}</span>}
      {active&&<span>{continuous?'连续值守 · 每段最长 '+seconds+' 秒':'按需轮询'}</span>}
      {row.retain_before&&<span>报警前留图</span>}
      <span>烟雾告警线 {pct(row.threshold)}</span><span>{row.has_view?'已登记视野':'未登记视野，无法按位置补查'}</span></div>
    {!active&&(row.channels.length?<div className="iv-setup"><label>视频通道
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
      {continuous&&selected?.history_consent&&<label className="iv-prior">
        <input type="checkbox" checked={retainBefore} disabled={busy||asking}
          onChange={e=>keep(e.target.checked?selected.history_consent:null)}/>
        保留报警前画面（每次最多 8 张）</label>}
      {selected&&!canStream&&<small>该机位仅支持按需轮询。</small>}
    </div>:<p>请先在视频网关授权可用通道。</p>)}
    {active&&!current&&<p className="ia-warn">授权或办理设置已变化，请停止后重新核对。</p>}
    {current&&row.overdue&&<p role="alert">未收到新的值守结果，请检查采集服务。</p>}
    {row.issue&&<p className="ia-warn">{row.issue} · {time(row.due)} 后重试</p>}
    {row.window_error&&<p className="ia-warn">报警前画面保存失败，请检查存储。</p>}
    {row.window_full&&<p className="ia-warn">报警前画面暂存已满，旧图到期后自动恢复。报警照常发送。</p>}
    {latest&&<div className="iv-result" data-routine={!latest.alarm&&!detail&&!latest.quality&&!latest.processor_issue&&!latest.degraded}>
      {frame&&Photo&&(currentImage||(!detail&&(!latest.alarm||frame.alarm)))&&<div className={changed?'iv-area-check':undefined}><Photo key={frame.signal}
        url={url+'/'+row.grant_id+'/frame/'+frame.signal}
        renderPreview={frame.focus?props=><WatchFocus key={props.src} {...props} box={frame.focus}/>:undefined}
        requestFile={requestFile} label={currentImage?'值守画面':'上次留图'}/>{(!changed||!currentImage)&&
          <small>{currentImage?'值守画面':frame.alarm?'上次报警画面':'上次留图'} {time(frame.at)}</small>}</div>}
      <div><strong className={latest.alarm?'iv-alarm':''}>
        {latest.alarm?'疑似烟雾 · '+pct(latest.score):missing?'未收到现场画面':returning?'已收到画面':
          changed?'请核对监测区域':limited?'无法看清监测区域':
          unclear?'请核对监控画面':latest.review_revision||['weak','persistent','broad'].includes(latest.category)?'画面有疑点':'未达告警线 · '+pct(latest.score)}</strong>
        <small>{time(latest.at)} · {latest.count} 帧</small>
        {detail&&<p className="ia-warn">{detail}</p>}
        {latest.reason!==detail&&!changed&&(latest.alarm||(!missing&&!returning&&(!limited||latest.category!=='insufficient')))&&<p>{latest.reason}</p>}
        {latest.processor_issue&&<small>{latest.processor_issue}</small>}
        {latest.duplicate&&<small>画面重复，已保留原记录</small>}
        {!missing&&latest.quality&&latest.quality!==latest.reason&&latest.quality!==detail&&<small>{latest.quality}</small>}
        {latest.degraded&&<small>辅助识别暂不可用</small>}
      </div></div>}
    {supplement&&<p className="iv-view">{time(supplement.at)} · {supplement.duplicate?'补查画面重复':'已补查'}　{supplement.basis}</p>}
    {asking&&<p>{active?<>停止值守、抽查和本机学习，保留复核记录。{row.retain_before&&'同时清除暂存的报警前画面。'}</>:
      <>授权“{selected.name}”为{row.subject}{continuous?'连续值守':'按需轮询'}，保存核查画面并上报告警。
        {retainBefore&&'每次报警另存最多 8 张报警前画面，保留 7 天，每个机位最多 64 MB。停止值守时清除。'}
        {continuous&&<small className="iv-limit">按有效授权分段取流，每段最长 {seconds} 秒。达到频次上限、处于冷却期或通道繁忙时可能暂停。</small>}</>}</p>}
    <div className="ia-actions">
      {asking?<><button disabled={busy} onClick={()=>ask(null)}>取消</button>
        <button className="ia-primary" disabled={busy||(!active&&!canStart)} onClick={()=>act(active?'stop':'start')}>
          {active?'确认停止':'确认开启'}</button></>:active?
        <><button disabled={busy} onClick={()=>ask(confirmation)}>停止值守</button>
          {current&&<button disabled={busy||row.reading||row.streaming||row.requested} onClick={()=>act('check')}>
            {row.requested?'复查已安排':'立即复查'}</button>}</>:
        <button disabled={busy||!canStart} className="ia-primary" onClick={()=>ask(confirmation)}>开启值守</button>}
    </div>
    {current&&<IndustryVideoReview {...{row,url,requestJSON,requestFile,Photo,busy,setBusy}}
      check={()=>act('check')} reading={row.reading||row.streaming||row.requested}/>}
  </article>;
}

export default function IndustryVideo({base,requestJSON,Photo,requestFile,busy,setBusy,sources,settings}){
  const [info,set]=useState(null),[error,warn]=useState(''),[retry,refresh]=useState(0),[note,say]=useState('');
  const generation=useRef(0),url=base+'/video-watch';
  useEffect(()=>{
    const n=++generation.current;
    let timer;
    const read=async()=>{
      try{
        const result=await requestJSON(url,{cache:'no-store'});
        if(n===generation.current){
          set(result);warn('');
          if(result.rows.some(r=>r.active))timer=setTimeout(read,5000);
        }
      }catch{if(n===generation.current)warn('读取失败，请刷新后重试。');}
    };
    read();
    return ()=>{generation.current++;clearTimeout(timer);};
  },[url,requestJSON,retry]);
  async function save(body){
    generation.current++;setBusy(true);warn('');say('');
    try{
      await requestJSON(url,{method:'PUT',body:JSON.stringify(body)});
      say(({check:'已安排复查',start:'已开启值守',stop:'已停止值守'})[body.action]);
      refresh(v=>v+1);return true;
    }catch(e){warn(e?.message||'保存失败，请刷新后重试。');return false;}
    finally{setBusy(false);}
  }
  return <section className="iv-watch">
    <div className="ia-bar"><h3>烟雾监测</h3><button disabled={busy} onClick={()=>{say('');refresh(v=>v+1);}}>刷新状态</button></div>
    {error&&<p role="alert">{error}</p>}
    {note&&<small role="status">{note}</small>}
    {!info&&!error&&<p role="status">正在读取机位…</p>}
    {info&&(!info.rows.length?<div className="ia-empty">
      <p>请添加摄像头来源，选择烟雾概率和对应的监测对象。</p>
      <button disabled={busy} onClick={sources}>设置监测来源</button></div>:<>
      {!info.enabled&&<button disabled={busy} onClick={settings}>去开启智能体办理</button>}
      {!info.ready&&<p className="ia-warn">本地烟雾识别服务未就绪</p>}
      {info.rows.map(row=><Camera key={row.grant_id+':'+(row.review_scope||row.version)} ready={info.ready&&info.enabled}
        {...{row,busy,save,url,Photo,requestFile,requestJSON,setBusy}}/>)}
    </>)}
  </section>;
}
