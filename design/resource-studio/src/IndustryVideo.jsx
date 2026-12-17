import React,{useState,useEffect,useRef} from 'react';
import './industry-video.css';
import IndustryVideoReview from './IndustryVideoReview';

const time=s=>new Date(s).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const pct=n=>Math.round(n*1000)/10+'%';

function Camera({row,save,busy,ready,url,Photo,requestFile,requestJSON,setBusy}){
  const [chosen,select]=useState(''),[asking,ask]=useState(false);
  const selected=row.channels.find(c=>c.id===(chosen||row.channel_id));
  const {active,current,latest,frame,supplement}=row;
  const currentImage=frame&&latest&&new Date(frame.at).getTime()===new Date(latest.at).getTime();
  const limited=latest?.visibility==='limited';
  const unclear=latest?.visibility==='unknown';
  const detail=limited?'画面细节不足，请调看其他机位。':unclear?'画面质量检查失败，请复查。':
    latest?.visibility==='partial'?'部分画面细节不足。':'';
  const status=!active?'未开启':!current?'待核对':row.overdue?'值守中断':
    row.issue?'等候重试':limited?'视野受限':unclear?'画面待核':detail?'视野部分受限':
      row.reading?'正在分析':!latest?'等待画面':'值守中';
  const act=async action=>{
    const ok=await save({grant_id:row.grant_id,grant_version:row.grant_version,version:row.version,
      action,...(action==='start'?{channel_id:selected.id,monitoring_consent:selected.monitoring_consent}:{})});
    if(ok)ask(false);
    return ok;
  };
  return <article className="iv-camera">
    <div className="ia-bar"><strong>{row.subject} · {row.name}</strong>
      <b className={current&&!row.issue&&!row.overdue&&!detail?'iv-ok':''}>{status}</b></div>
    <div className="iv-meta">{active&&selected&&<span>{selected.name}</span>}
      <span>烟雾告警线 {pct(row.threshold)}</span><span>{row.has_view?'已登记视野':'未登记视野，无法按位置补查'}</span></div>
    {!active&&(row.channels.length?<label>视频通道
      <select disabled={busy||asking} value={selected?.id||''} onChange={e=>select(e.target.value)}>
        <option value="">选择对应机位</option>
        {row.channels.map(c=><option key={c.id} value={c.id}>{c.gateway} · {c.name}</option>)}
      </select></label>:<p>请先在视频网关授权可用通道。</p>)}
    {active&&!current&&<p className="ia-warn">授权或办理设置已变化，请停止后重新核对。</p>}
    {current&&row.overdue&&<p role="alert">未收到新的值守结果，请检查采集服务。</p>}
    {row.issue&&<p className="ia-warn">{row.issue} · {time(row.due)} 后重试</p>}
    {latest&&<div className="iv-result" data-routine={!latest.alarm&&!detail&&!latest.quality&&!latest.processor_issue&&!latest.degraded}>
      {frame&&Photo&&(currentImage||(!detail&&!latest.alarm))&&<div><Photo url={url+'/'+row.grant_id+'/frame/'+frame.signal}
        requestFile={requestFile} label={currentImage?'值守画面':'上次留图'}/><small>{currentImage?'值守画面':'上次留图'} {time(frame.at)}</small></div>}
      <div><strong className={latest.alarm?'iv-alarm':''}>
        {latest.alarm?'疑似烟雾 · '+pct(latest.score):limited?'无法看清监测区域':
          unclear?'请核对监控画面':'未达告警线 · '+pct(latest.score)}</strong>
        <small>{time(latest.at)} · {latest.count} 帧</small>
        {detail&&<p className="ia-warn">{detail}</p>}
        {latest.reason!==detail&&(!limited||latest.alarm||latest.category!=='insufficient')&&<p>{latest.reason}</p>}
        {latest.processor_issue&&<small>{latest.processor_issue}</small>}
        {latest.duplicate&&<small>画面重复，已保留原记录</small>}
        {latest.quality&&latest.quality!==latest.reason&&latest.quality!==detail&&<small>{latest.quality}</small>}
        {latest.degraded&&<small>辅助识别暂不可用</small>}
      </div></div>}
    {supplement&&<p className="iv-view">{time(supplement.at)} · {supplement.duplicate?'补查画面重复':'已补查'}　{supplement.basis}</p>}
    {asking&&<p>{active?'停止值守、抽查和本机学习，保留复核记录。':
      `授权“${selected?.name}”为${row.subject}自动值守、保存核查画面并上报告警。`}</p>}
    <div className="ia-actions">
      {asking?<><button disabled={busy} onClick={()=>ask(false)}>取消</button>
        <button className="ia-primary" disabled={busy||(!active&&(!selected||!ready))} onClick={()=>act(active?'stop':'start')}>
          {active?'确认停止':'确认开启'}</button></>:active?
        <><button disabled={busy} onClick={()=>ask(true)}>停止值守</button>
          {current&&<button disabled={busy||row.reading||row.requested} onClick={()=>act('check')}>
            {row.requested?'复查已安排':'立即复查'}</button>}</>:
        <button disabled={busy||!selected||!ready} className="ia-primary" onClick={()=>ask(true)}>开启值守</button>}
    </div>
    {current&&<IndustryVideoReview {...{row,url,requestJSON,requestFile,Photo,busy,setBusy}}
      check={()=>act('check')} reading={row.reading||row.requested}/>}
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
