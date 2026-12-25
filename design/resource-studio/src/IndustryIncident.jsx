import React,{useCallback,useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {AlertTitle,useDisplayReceipt} from './IndustryAlertDisplay.jsx';
import IndustryInfrared from './IndustryInfrared';
import {WatchFocus} from './IndustrySmokeFocus.jsx';
import './industry-incident.css';

const displayTime=value=>value?new Date(value).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
}):'';
const sourceLabels={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像',field:'现场核查'};
const verdictLabels={alarm:'发现异常',clear:'未见异常',unknown:'无法核实'};
const pad=value=>String(value).padStart(2,'0');

const cameraClock=new Intl.DateTimeFormat('zh-CN',{
  timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',
  second:'2-digit',hourCycle:'h23'
});
export function cameraSummary(text){
  const score=/^烟雾概率 (\d+(?:\.\d+)?)，阈值 (\d+(?:\.\d+)?)(.*)$/.exec(text||'');
  if(!score)return text;
  const [value,limit]=score.slice(1,3).map(Number);
  if(value>1||limit>1)return text;
  const percent=n=>Number((n*100).toFixed(1))+'%';
  if(value!==limit&&percent(value)===percent(limit))return text;
  return '烟雾评分 '+percent(value)+(value>=limit?' ≥ ':' < ')+percent(limit)+' 告警线'+score[3].replace('，未达告警线','');
}

export function CameraTimes({entry}){
  return <>{[['拍摄',entry.observed_at],['接收',entry.camera_received_at]].map(([label,value],i)=>
    <React.Fragment key={label}>{i>0&&' · '}<time dateTime={value}>{label} {cameraClock.format(new Date(value))}</time></React.Fragment>)}</>;
}

export function AckStatus({alert}){
  const [now,setClock]=useState(Date.now);
  const until=alert?.waiting&&!alert.escalated?Date.parse(alert.deadline_at):NaN;
  useEffect(()=>{
    if(!Number.isFinite(until)||until<=Date.now())return;
    const timer=window.setInterval(()=>{
      const time=Date.now();
      setClock(time);
      if(time>=until)window.clearInterval(timer);
    },1000);
    return ()=>window.clearInterval(timer);
  },[until]);
  if(!alert)return null;
  if(!alert.waiting)return alert.acknowledged_at&&alert.stage!=='archived'
    ?<span className="ia-ack-done">{alert.role} · 已签收 {displayTime(alert.acknowledged_at)}</span>:null;
  const seconds=Math.ceil((until-now)/1000);
  const label=alert.escalated?'已升级至'+(alert.escalated_to||'工作区管理员'):
    seconds<=0?'签收超时':Number.isFinite(seconds)?'待签收 '+pad(Math.floor(seconds/60))+':'+pad(seconds%60):'待签收';
  return <span className="ia-ack">{alert.role&&alert.role+' · '}{label}</span>;
}

const exactTime=value=>value&&Number.isFinite(Date.parse(value))?cameraClock.format(new Date(value)):'';
const alertTime=item=>item.alert.escalated_at||item.alert.restored_at||item.alert.started_at;
const alertKey=item=>item&&[item.id,item.alert.stage,item.alert.split_version,item.alert.escalated,alertTime(item)].join(':');

// Only a user gesture may create or resume the audio context. Never persist
// consent, play the current backlog on enable, or keep sound alive after exit.
function releaseSound(ctx){
  if(!ctx)return;
  ctx.onstatechange=null;
  if(ctx.state!=='closed')ctx.close()?.catch(()=>{});
}

function chime(ctx,urgent=false){
  if(ctx.state!=='running')throw Error();
  const wave=ctx.createOscillator(),gain=ctx.createGain(),at=ctx.currentTime;
  wave.frequency.setValueAtTime(urgent?1040:740,at);
  wave.frequency.setValueAtTime(urgent?1320:940,at+.13);
  gain.gain.setValueAtTime(0,at);
  gain.gain.linearRampToValueAtTime(.12,at+.015);
  gain.gain.exponentialRampToValueAtTime(.001,at+.39);
  wave.connect(gain);gain.connect(ctx.destination);
  wave.onended=()=>{wave.disconnect();gain.disconnect();};
  wave.start(at);wave.stop(at+.4);
}

function useAlertSound(path){
  const audio=useRef(null),arming=useRef(null);
  const [state,setState]=useState('off');
  const stop=useCallback((next='off')=>{
    window.clearTimeout(arming.current);
    const ctx=audio.current;
    audio.current=null;
    releaseSound(ctx);
    setState(next);
  },[]);
  useEffect(()=>{
    setState('off');
    const exit=()=>stop();
    const verify=()=>{
      if(audio.current&&arming.current===null&&audio.current.state!=='running')stop('failed');
    };
    window.addEventListener('pagehide',exit);
    window.addEventListener('focus',verify);
    document.addEventListener('visibilitychange',verify);
    return ()=>{
      window.removeEventListener('pagehide',exit);
      window.removeEventListener('focus',verify);
      document.removeEventListener('visibilitychange',verify);
      window.clearTimeout(arming.current);
      releaseSound(audio.current);
      audio.current=null;
    };
  },[path,stop]);
  const play=useCallback(urgent=>{
    if(audio.current&&arming.current===null)try{chime(audio.current,urgent);}catch{stop('failed');}
  },[stop]);
  async function enable(){
    if(audio.current)return;
    let ctx;
    try{
      const Audio=window.AudioContext||window.webkitAudioContext;
      ctx=new Audio();
      audio.current=ctx;
      setState('arming');
      arming.current=window.setTimeout(()=>{if(audio.current===ctx)stop('failed');},3000);
      if(ctx.state!=='running')await ctx.resume();
      if(audio.current!==ctx)return;
      window.clearTimeout(arming.current);
      arming.current=null;
      chime(ctx);
      ctx.onstatechange=()=>{
        if(audio.current===ctx&&ctx.state!=='running')stop('failed');
      };
      setState('on');
    }catch{if(!ctx||audio.current===ctx)stop('failed');}
  }
  const controls=<div className="ia-sound">
    {state==='on'?<><span>本页提示音已开启</span>
      <button type="button" onClick={()=>play(false)}>试响</button>
      <button type="button" onClick={()=>stop()}>关闭提示音</button></>:<>
      <span>{state==='failed'?'提示音不可用':'本页提示音'}</span>
      <button type="button" disabled={state==='arming'} onClick={enable}>
        {state==='arming'?'正在开启…':state==='failed'?'重新试响并开启':'开启并试响'}</button></>}
  </div>;
  return {state,play,controls};
}

// A real modal sits above every stacking context. Keep an unobtrusive cue
// inside the open map/assistant without closing it or replacing a draft.
function useScene(root){
  const [scene,change]=useState(null);
  useEffect(()=>{
    const desk=root.current?.closest('.ia-desk');
    if(!desk)return;
    const find=()=>change(desk.querySelector(':scope > dialog.fx-scene'));
    const observer=new window.MutationObserver(find);
    observer.observe(desk,{childList:true});
    find();
    return ()=>observer.disconnect();
  },[root]);
  return scene;
}

// Keep the queue in sync with this authorized response. Never keep titles
// or receipt tokens from a previous page, handoff or permission scope.
function noticeItems(data){
  const items=new Map();
  for(const item of [data.recent||data.items[0],data.also_pending,...data.items]){
    if(item)items.set(alertKey(item),item);
  }
  return [...items.values()].sort((a,b)=>Number(b.alert.escalated)-Number(a.alert.escalated));
}

function alertCaption(item){
  return item.title+(item.subject&&!item.title.includes(item.subject)?' · '+item.subject:'');
}

function cameraInterval(item){
  const seconds=item.camera_gap_seconds;
  if(!Number.isInteger(seconds)||seconds<0)return '';
  const ms=item.camera_gap_ms;
  if(seconds===0&&Number.isInteger(ms)&&ms>=0&&ms<1000){
    const elapsed=ms?' '+ms+' 毫秒':'不足 1 毫秒';
    return '同机位画面相隔'+elapsed+(item.capture_reversed?' · 较早画面后到':'');
  }
  if(item.capture_reversed)return '同机位较早画面后到';
  const gap=seconds===0?'不足 1 秒':seconds<60?' '+seconds+' 秒':
    ' '+Math.floor(seconds/60)+' 分'+(seconds%60?' '+seconds%60+' 秒':'钟');
  return '同机位画面相隔'+gap;
}

// Include the latest alert outside the displayed page. Keep a high-water
// mark when items leave the queue so going back a page cannot replay them.
function arrivals(tracker,items,latest){
  const seen=tracker.seen;
  const fresh=[];
  for(const item of items){
    const key=alertKey(item),time=Date.parse(alertTime(item));
    if(tracker.ready&&!seen.has(key)&&(item.display_token||!Number.isFinite(time)||time>=tracker.time))fresh.push(item);
    seen.add(key);
  }
  const time=latest&&Date.parse(alertTime(latest));
  if(Number.isFinite(time))tracker.time=Math.max(tracker.time,time);
  tracker.ready=true;
  while(seen.size>512)seen.delete(seen.values().next().value);
  return fresh;
}

export function IncidentBell({path,requestJSON,currentId,version,locked,open,quiet,deny,onArrival}){
  const [feed,setFeed]=useState(null),[failed,fail]=useState(false);
  const show=useDisplayReceipt(path,requestJSON,failed);
  const [expanded,expand]=useState(false),[reload,retry]=useState(0);
  const [offset,page]=useState(0),[reminders,notify]=useState([]);
  const deferred=useRef(new Set());
  const root=useRef(null);
  const {state,play,controls}=useAlertSound(path);
  const scene=useScene(root);
  const [hidden,hide]=useState(null);
  const tracker=useRef({ready:false,time:0,seen:new Set()});
  useEffect(()=>{if(quiet)expand(false);},[quiet,currentId]);
  useEffect(()=>{
    let disposed=false,timer,deadline,active;
    async function poll(){
      if(disposed||active)return;
      window.clearTimeout(timer);
      const request=new AbortController();
      active=request;
      // A visible duty screen needs headroom within the alarm delivery window.
      // Keep hidden pages on the lower rate and never overlap requests.
      let delay=document.visibilityState==='visible'?3000:10000;
      try{
        // Some clients keep awaiting a stalled response after abort. Race the
        // entire JSON read and ignore any late response from an older attempt.
        const timeout=new Promise((_,reject)=>{
          deadline=window.setTimeout(()=>{
            reject(Error('告警读取超时'));request.abort();
          },8000);
        });
        const data=await Promise.race([timeout,requestJSON(path+'/alerts'+(offset?'?offset='+offset:''),
          {cache:'no-store',signal:request.signal})]);
        if(disposed)return;
        if(!Array.isArray(data?.items)||!Number.isInteger(data.total))throw Error();
        // A visible inbox offers the next unseen incident only after the
        // prior title was actually in view. Do not accelerate hidden pages.
        if(data.also_pending?.display_token && document.visibilityState==='visible'
          && (root.current?.querySelector('.ia-inbox')||scene||quiet))delay=1200;
        const latest=data.recent||data.items[0],last=tracker.current.ready;
        const titles=noticeItems(data),incoming=arrivals(tracker.current,titles,latest);
        // One short cue per delivery, even if the same incident is also
        // present in "recent". An escalation is a distinct delivery.
        if(incoming.length){
          play(incoming.some(item=>item.alert.escalated));
          if(scene)onArrival?.(n=>n+1);
        }
        if(latest&&(!last||incoming.length)&&!quiet&&!scene)expand(true);
        const incomingKeys=new Set(incoming.map(alertKey));
        const offered=titles.filter(item=>item.id!==currentId&&!deferred.current.has(alertKey(item)));
        // Keep siblings until handled or no longer authorized. First-display
        // offers can arrive out of order, even behind the current list page.
        notify(old=>!quiet&&!scene?[]:offered.filter(item=>item.display_token||
          incomingKeys.has(alertKey(item))||old.includes(alertKey(item))||
          (scene&&item.id===latest?.id)).map(alertKey));
        if(data.offset!=null&&data.offset!==offset)page(data.offset);
        setFeed(data);fail(false);
      }catch(e){
        if(disposed)return;
        if([401,403].includes(e?.status)){disposed=true;deny();return;}
        delay=3000;
        fail(true);
      }finally{
        window.clearTimeout(deadline);
        active=null;
        if(!disposed)timer=window.setTimeout(poll,delay);
      }
    }
    const focus=()=>{if(document.visibilityState!=='hidden')poll();};
    poll();
    window.addEventListener('focus',focus);
    document.addEventListener('visibilitychange',focus);
    return ()=>{
      disposed=true;active?.abort();
      window.clearTimeout(timer);window.clearTimeout(deadline);
      window.removeEventListener('focus',focus);
      document.removeEventListener('visibilitychange',focus);
    };
  },[path,currentId,version,quiet,reload,requestJSON,deny,offset,play,scene,onArrival]);
  useEffect(()=>{
    if(!expanded)return;
    const outside=e=>{if(!root.current?.contains(e.target))expand(false);};
    const escape=e=>{if(e.key==='Escape')expand(false);};
    document.addEventListener('pointerdown',outside);
    document.addEventListener('keydown',escape);
    return ()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape);};
  },[expanded]);
  const escalated=feed?.has_escalated??feed?.items.some(item=>item.alert.escalated);
  const latest=feed?.recent||feed?.items[0],start=feed?.offset||0;
  const extra=feed?.also_pending;
  const pinned=latest&&(extra||!feed.items.some(item=>item.id===latest.id)
    ||(!start&&feed.items.length>1&&feed.items[0].id!==latest.id));
  const queue=feed&&!failed?noticeItems(feed).filter(item=>
    item.id!==currentId&&reminders.includes(alertKey(item))):[];
  // Reserve space for both the newest alarm and the next unseen camera.
  // Three old escalations must not hide all subsequent deliveries.
  const pinnedKeys=new Set([alertKey(latest),alertKey(extra)]);
  const shown=queue.length>3
    ? [...queue].sort((a,b)=>Number(pinnedKeys.has(alertKey(b)))-Number(pinnedKeys.has(alertKey(a)))).slice(0,3)
    : queue;
  const remaining=queue.length-shown.length;
  function defer(item){
    const key=alertKey(item);
    deferred.current.add(key);
    if(deferred.current.size>512)deferred.current.delete(deferred.current.values().next().value);
    notify(old=>old.filter(k=>k!==key));
  }
  function view(item){
    expand(false);defer(item);
    if(currentId!==item.id)open(item.id);
  }
  const entry=item=><button key={item.id} className="ia-alert-item" disabled={locked} onClick={()=>view(item)}>
    <AlertTitle as="b" item={item} show={show}>{alertCaption(item)}</AlertTitle>
    <small>{exactTime(item.alert.started_at)} {cameraInterval(item)} · {item.alert.restored_at&&'恢复独立处置 · '}{item.can_handle?'待我签收':item.current_step_name}</small>
    <AckStatus alert={item.alert}/>
  </button>;
  return <div ref={root} className="ia-alerts">
    <button type="button" className="ia-alert-toggle" aria-expanded={expanded} aria-live="polite"
      data-notice={!!feed?.total||failed||state==='failed'}
      onClick={()=>expand(!expanded)}>
      {failed?'告警连接中断'+(feed?.total?' · 待签收 '+feed.total:''):feed?.total?(escalated?'已升级 · ':'紧急 · ')+'待签收 '+feed.total:'告警提醒'}
      {state==='on'&&<svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor"
        strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" role="img" aria-label="提示音已开启">
        <path d="M2 7h3l5-4v14l-5-4H2z M13 7q3 3 0 6 M16 4q5 6 0 12"/></svg>}
      {state==='failed'&&' · 提示音不可用'}
    </button>
    {scene&&(shown.length>0||((failed||state==='failed')&&hidden!==(failed?'failed':state)))&&createPortal(
      <div className="ia-scene-alert" role="alert">
        {shown.length?shown.map(item=><div className="ia-scene-row" key={alertKey(item)}>
          <AlertTitle as="span" item={item} show={show}>
            {item.alert.escalated?'告警升级':item.alert.restored_at?'恢复独立处置':'待签收'} {exactTime(item.alert.restored_at||item.alert.started_at).slice(-8)} · {alertCaption(item)}
          </AlertTitle>
          <button type="button" onClick={()=>defer(item)}>收起提醒</button>
        </div>):<div className="ia-scene-row">
          <span>{failed?'告警连接中断，正在重试':'提示音不可用'}</span>
          <button type="button" onClick={()=>hide(failed?'failed':state)}>收起提醒</button>
        </div>}
        {remaining>0&&<small>另有 {remaining} 条提醒</small>}
      </div>,scene)}
    {!scene&&!expanded&&shown.length>0&&<section className="ia-inbox ia-arrival" role="alert">
      {shown.map(item=><article key={alertKey(item)}>
        <b>{item.alert.escalated?'告警升级':item.alert.restored_at?'恢复独立处置':'新告警'} · {exactTime(item.alert.restored_at||item.alert.started_at)}</b>
        <AlertTitle as="p" item={item} show={show}>{alertCaption(item)}</AlertTitle>
        <button type="button" onClick={()=>defer(item)}>稍后</button>
        <button type="button" disabled={locked} onClick={()=>view(item)}>查看告警</button>
      </article>)}
      {remaining>0&&<small>另有 {remaining} 条提醒</small>}
    </section>}
    {expanded&&<section className="ia-inbox" aria-label="紧急告警">
      <div className="ia-bar">
        <b>紧急告警</b>
        <button type="button" aria-label="收起紧急告警" onClick={()=>expand(false)}>×</button>
      </div>
      {controls}
      {failed?<div role="alert">连接中断，正在重试{feed?.total?' · 上次记录':''}
        <button type="button" onClick={()=>retry(v=>v+1)}>立即重试</button></div>:
        !feed?<p>正在连接…</p>:!feed.total&&<p>暂无待签收告警</p>}
      {feed?.total>20&&<div className="ia-alert-pages">
        <button type="button" disabled={!start} onClick={()=>page(start-20)}>上一页</button>
        <small>{start+1}–{start+feed.items.length} / {feed.total}</small>
        <button type="button" disabled={!feed.more} onClick={()=>page(start+20)}>下一页</button>
      </div>}
      {pinned&&<div className="ia-latest">{extra?'待签收告警':'最新告警'}{entry(latest)}{extra&&entry(extra)}</div>}
      {feed?.items.filter(item=>(!pinned||item.id!==latest.id)&&item.id!==extra?.id).map(entry)}
    </section>}
  </div>;
}

// Only update event metadata. Never let a poll replace a draft, its signed
// evidence, or the step/version used by an in-flight action.
export function useIncident({task,base,requestJSON,locked,deny,recheck,dirty,refreshTask}){
  const frameViewer=useRef(null);
  const [moved,setMoved]=useState(false),[askReload,ask]=useState(false);
  const [snapshot,setSnapshot]=useState(task);
  const [stale,flag]=useState(false),[error,warn]=useState('');
  const [revision,refresh]=useState(0),[busy,wait]=useState(false);
  const [checked,check]=useState(null),[updated,markUpdated]=useState(false);
  useEffect(()=>{
    setSnapshot(task);check(null);flag(false);warn('');setMoved(false);ask(false);
  },[task]);
  const active=!!(task.alert||task.incident_evidence||task.aircraft_review)&&task.status!=='completed';
  const wanted=useRef(false),confirmed=useRef(recheck);
  useEffect(()=>{
    if(!active||locked||moved)return;
    const control=new AbortController();
    let timer;
    const explicit=wanted.current;
    if(confirmed.current!==recheck){
      confirmed.current=recheck;
      flag(true);check(null);markUpdated(true);
    }
    async function update(allowChanges){
      try{
        const fresh=await requestJSON(base,{signal:control.signal,cache:'no-store'});
        if(control.signal.aborted)return;
        if(fresh?.id!==task.id||fresh.version!==task.version||fresh.current_step_id!==task.current_step_id){
          setMoved(true);check(null);wait(false);wanted.current=false;
          warn('办理进度已变化，请重新读取任务。');
          return;
        }
        warn('');
        const changed=fresh.incident_evidence?.token!==snapshot.incident_evidence?.token;
        const deciding=(task.coordination?.stage==='decide'||(task.coordination?.stage==='field'&&snapshot.incident_evidence?.fire))&&task.can_handle&&task.status==='in_progress';
        const canUpdate=allowChanges||!changed||!deciding;
        setSnapshot(previous=>({...previous,alert:fresh.alert,aircraft_review:fresh.aircraft_review,
          dispatch_group:fresh.dispatch_group,
          ...(canUpdate?{incident_evidence:fresh.incident_evidence,coordination:fresh.coordination}:{})}));
        if(changed&&deciding)markUpdated(true);
        if(allowChanges){
          flag(false);check(null);
        }else if(!canUpdate){
          flag(true);check(null);
        }
      }catch(e){
        if(control.signal.aborted)return;
        if([401,403,404].includes(e.status)){deny();return;}
        warn('未能更新核查进度');
      }finally{
        if(!control.signal.aborted){
          wanted.current=false;
          wait(false);
          timer=window.setTimeout(()=>update(false),10000);
        }
      }
    }
    if(explicit)update(true);
    else timer=window.setTimeout(()=>update(false),10000);
    return ()=>{control.abort();window.clearTimeout(timer);};
  },[task,active,locked,requestJSON,base,recheck,revision,deny,snapshot.incident_evidence?.token,moved]);
  const reload=()=>{
    if(moved){
      if(dirty)ask(true);
      else refreshTask();
      return;
    }
    wanted.current=true;wait(true);refresh(v=>v+1);
  };
  const evidence=snapshot.incident_evidence;
  const reviewing=task.coordination?.stage==='field'&&!!evidence?.fire;
  const deciding=task.coordination?.stage==='decide'||reviewing;
  const needsReview=deciding&&task.status==='in_progress'&&task.can_handle&&!!evidence&&
    (updated||(reviewing?evidence.fire.revised:evidence.conflict||evidence.changed));
  const reviewed=!!evidence?.token&&checked===evidence.token;
  return {alert:snapshot.alert,dispatchGroup:snapshot.dispatch_group,coordination:snapshot.coordination,aircraft:snapshot.aircraft_review,evidence,needsReview,reviewed,
    confirm:value=>check(value?evidence.token:null),stale,reload,busy,error,frameViewer,
    moved,askReload,keepDraft:()=>ask(false),reread:()=>{ask(false);refreshTask();},
    requestJSON,taskId:task.id,taskVersion:task.version,
    block:moved||deciding&&(stale||!!error||needsReview&&!reviewed||busy||(!reviewing&&snapshot.aircraft_review?.pending)),
    token:deciding?evidence?.token:null};
}

function SourceReview({channels,entries,rows,frameViewer}){
  const [active,select]=useState(null);
  const selected=channels.find(c=>c.name===active);
  function find(index){
    const frame=entries[index]?.frame;
    if(frame&&frameViewer?.current?.(frame))return;
    const item=rows.current[index];
    if(!item)return;
    item.closest('details').open=true;
    item.focus({preventScroll:true});
    item.scrollIntoView({block:'center'});
  }
  return <>
    <div className="ia-source-list" role="group" aria-label="按来源核对">
      {channels.map(channel=><button type="button" key={channel.name} data-tone={channel.tone}
        aria-expanded={channel===selected} onClick={()=>select(channel===selected?null:channel.name)}>
        <b>{channel.name}</b>
        <span>{channel.label}</span>
      </button>)}
    </div>
    {selected&&<section className="ia-source-detail" aria-label={selected.name+'依据'}>
      <div><b>{selected.name} · {selected.label}</b>
        <button type="button" onClick={()=>select(null)}>收起</button>
      </div>
      {selected.reports.map((report,i)=><div key={i}>
        <span>{report.text}</span>
        {report.at&&Number.isFinite(Date.parse(report.at))&&
          <time dateTime={report.at}>{cameraClock.format(new Date(report.at))}</time>}
      </div>)}
      {selected.items.map(i=>{
        const item=entries[i];
        return item&&<button key={i} type="button" onClick={()=>find(i)}>
          <span>{item.camera_name&&<b>{item.camera_name} · </b>}{item.frame?cameraSummary(item.summary):item.summary}
            {item.basis&&<small>{item.basis}</small>}</span>
          {item.thermal_received_at?<span className="ia-thermal-clocks">
            <time dateTime={item.observed_at}>观测 {exactTime(item.observed_at)}</time>
            <time dateTime={item.thermal_received_at}>接收 {exactTime(item.thermal_received_at)} ›</time>
          </span>:<time dateTime={item.observed_at}>{cameraClock.format(new Date(item.observed_at))} ›</time>}
        </button>;
      })}
      <p>{selected.guide}</p>
    </section>}
  </>;
}

function FlightPair({pair,base,Photo,requestFile}){
  const modal=useRef(null);
  const [open,setOpen]=useState(false);
  const [previewHeat,setPreviewHeat]=useState('loading');
  const [largeHeat,setLargeHeat]=useState('loading');
  const [largeVisible,setLargeVisible]=useState('loading');
  const [locating,setLocating]=useState(false),[points,setPoints]=useState(null);
  const aligned=open&&largeHeat==='ready'&&largeVisible==='ready'&&
    [pair.registration?.forward,pair.registration?.reverse].every(matrix=>
      Array.isArray(matrix)&&matrix.length===6&&matrix.every(Number.isFinite));
  useEffect(()=>{
    if(!aligned){setLocating(false);setPoints(null);}
  },[aligned]);
  function pick(channel,u,v){
    const visible=channel==='visible';
    const [a,b,c,d,e,f]=pair.registration[visible?'forward':'reverse'];
    const x=a*u+b*v+c,y=d*u+e*v+f;
    const paired=x>=0&&x<=1&&y>=0&&y<=1;
    setPoints({[channel]:{x:u,y:v,kind:'picked'},
      [visible?'thermal':'visible']:paired?{x,y,kind:'estimated'}:null});
  }
  const [denied,setDenied]=useState(false);
  const unavailable=useCallback(status=>{
    if(status===401||status===403){modal.current?.close();setDenied(true);}
  },[]);
  useEffect(()=>{
    if(!open)return;
    const close=()=>modal.current?.close();
    const hide=()=>{if(document.hidden)close();};
    document.addEventListener('visibilitychange',hide);
    window.addEventListener('pagehide',close);
    return ()=>{
      document.removeEventListener('visibilitychange',hide);
      window.removeEventListener('pagehide',close);
    };
  },[open]);
  if(denied)return <p role="alert">无人机画面访问权限已变更，请刷新材料。</p>;
  const reading=pair.thermal_reading;
  const temperature=Number.isFinite(reading?.peak_c)&&Number.isSafeInteger(reading.pixels_80c)&&reading.pixels_80c>=0?
    '最高表观温度 '+reading.peak_c.toFixed(1)+' °C　'+(reading.pixels_80c?
      reading.pixels_80c.toLocaleString('zh-CN')+' 个像素达到 80 °C':'未见 80 °C 以上区域'):null;
  const pictures=[['visible','可见光',pair.visible_at],['thermal','热红外',pair.thermal_at]].map(([channel,label,at])=>({
    channel,photo:{label,requestFile,onUnavailable:unavailable,url:base+'/flight-images/'+encodeURIComponent(pair.id)+'/'+channel},
    caption:(state,point)=><figcaption><span>{label}{point&&<span className="ia-point-label" data-kind={point.kind}>
      {point.kind==='picked'?'选定':'估计'}</span>}</span><time dateTime={at}>{cameraClock.format(new Date(at))}</time>
      {channel==='thermal'&&state==='ready'&&temperature&&
        <small className={reading.pixels_80c?'ia-hot-reading':''}>{temperature}</small>}
    </figcaption>
  }));
  return <section className="ia-flight-pair" aria-label="无人机回传">
    <div className="ia-bar"><b>无人机回传</b><small>北京时间</small>
      <button type="button" aria-haspopup="dialog" onClick={()=>{
        setLargeHeat('loading');setLargeVisible('loading');setLocating(false);setPoints(null);
        setOpen(true);modal.current.showModal();
      }}>同屏对照</button>
    </div>
    {pictures.map(({channel,photo,caption})=><figure key={channel}>
      <Photo {...photo} onImageState={channel==='thermal'?setPreviewHeat:undefined}/>{caption(previewHeat)}
    </figure>)}
    <dialog ref={modal} className="ia-flight-compare" aria-label="无人机同屏对照"
      onCancel={e=>e.stopPropagation()} onClose={e=>{if(!e.currentTarget.open)setOpen(false);}}>
      {open&&<>
        <div className="ia-bar"><b>无人机同屏对照</b><small>北京时间</small>
          {aligned&&<button type="button" className="ia-locate" aria-pressed={locating}
            onClick={()=>{setLocating(!locating);setPoints(null);}}>对照定位</button>}
          <button type="button" onClick={()=>modal.current.close()}>关闭对照</button>
          {aligned&&locating&&points&&(!points.visible||!points.thermal)&&
            <span className="ia-outside" role="status">超出另一画面范围</span>}
        </div>
        {pictures.map(({channel,photo,caption})=><figure key={channel}>
          {caption(largeHeat,aligned&&points?.[channel])}
          <Photo {...photo} onImageState={channel==='thermal'?setLargeHeat:setLargeVisible}
            renderInline={props=><div key={props.src} className="ia-flight-frame"
            onLoadCapture={({currentTarget,target})=>{
              currentTarget.style.setProperty('--ratio',target.naturalWidth/target.naturalHeight);
              (channel==='thermal'?setLargeHeat:setLargeVisible)('ready');
            }}>
            <WatchFocus {...props} point={aligned?points?.[channel]:null}
              onPick={aligned&&locating?(x,y)=>pick(channel,x,y):undefined}/>
          </div>}/>
        </figure>)}
      </>}
    </dialog>
  </section>;
}

export function IncidentEvidence({incident,locked,base,requestFile,Photo}){
  const rows=useRef([]);
  const keep=useRef(null);
  useEffect(()=>{if(incident.askReload)keep.current?.focus();},[incident.askReload]);
  const {alert,evidence,stale,busy,error,reload,needsReview,reviewed,confirm,requestJSON,taskId,taskVersion}=incident;
  const reports=alert?.reports||[];
  const entries=evidence?.items||[];
  const highlights=evidence?.fusion?.highlights??evidence?.fusion?.reasons;
  const pair=evidence?.flight_images;
  const showPair=!stale&&!error&&Photo&&requestFile&&pair?.id&&
    [pair.visible_at,pair.thermal_at].every(at=>Number.isFinite(Date.parse(at)));
  if(!entries.length&&!reports.length&&!showPair&&!evidence?.fusion&&!error&&!stale&&!needsReview&&!evidence?.message&&!evidence?.token)return null;
  return <section className="ia-incident-evidence" aria-label="核查依据">
    <div className="ia-bar"><b>核查依据</b>
      {alert?.stage!=='archived'&&<button disabled={busy||locked} type="button" onClick={reload}>
        {busy?'正在核对…':incident.moved?'重新读取任务':'刷新材料'}</button>}
    </div>
    {stale&&!incident.moved&&<p role="alert">观测已更新，请刷新材料后重新核对。</p>}
    {error&&<p role="alert">{error}</p>}
    {incident.askReload&&<div className="ia-warn" role="alert">
      重新读取会放弃本页未保存的修改。
      <div className="ia-actions">
        <button type="button" disabled={locked} ref={keep} onClick={incident.keepDraft}>保留修改</button>
        <button type="button" disabled={locked} onClick={incident.reread}>放弃修改并重新读取</button>
      </div>
    </div>}
    {!stale&&!error&&evidence?.fusion&&<div className={evidence.fusion.conflict?'ia-fusion is-conflict':'ia-fusion'}>
      <strong>{evidence.fusion.title}</strong>
      {evidence.fusion.channels?.length>0&&<SourceReview key={taskId+'/'+evidence.token}
        channels={evidence.fusion.channels} entries={entries} rows={rows} frameViewer={incident.frameViewer}/>}
      {!evidence.fusion.channels?.length&&evidence.fusion.sources.length>0&&
        <small>异常来源　{evidence.fusion.sources.join('、')}</small>}
      {highlights?.length>0&&<span>{highlights.join('。')}</span>}
    </div>}
    {!stale&&!error&&!entries.length&&!reports.length&&!showPair&&!evidence?.message&&!evidence?.fusion&&<small>暂无可核对的观测</small>}
    {!stale&&!error&&evidence?.message&&<p className={evidence.conflict||evidence.changed?'ia-incident-conflict':''}>{evidence.message}</p>}
    {!stale&&!error&&evidence?.conflict&&!evidence.message&&<p className="ia-incident-conflict">观测结果有分歧，需核对原始记录。</p>}
    {showPair&&<FlightPair key={JSON.stringify([base,taskId,taskVersion,evidence.token,pair.id,pair.visible_at,pair.thermal_at,pair.registration])}
      {...{pair,base,Photo,requestFile}}/>}
    {reports.length>0&&<details open={reports.length===1}>
      <summary>人工上报 · {reports.length} 条</summary>
      {reports.map((entry,i)=><div className="ia-report" key={i}>
        <b>{entry.title}</b><time>{displayTime(entry.at)}</time>
        {entry.note&&<p>{entry.note}</p>}
        {entry.hint_corrected?<p className="ia-incident-conflict">原画面的有烟判断已更正，请重新核查。</p>:
          entry.hint_region_changed&&<p className="ia-incident-conflict">烟羽标记已变更，请重新核查。</p>}
        {entry.hint_frame&&Photo&&<Photo key={entry.hint_frame} label="上报原图" requestFile={requestFile}
          smoke={entry.hint_region&&[{kind:'primary',box:entry.hint_region}]} markThumbnail primaryLabel="上报时位置"
          url={base+'/reports/'+entry.hint_frame+'/photo'}/>}
      </div>)}
    </details>}
    {!stale&&!error&&entries.length>0&&<details open={entries.length<=3||needsReview}>
      <summary>多源观测 · {evidence.total??entries.length} 条</summary>
      <div className="ia-observations">
        {entries.map((entry,i)=><div className="ia-report" key={i} tabIndex={-1} ref={el=>{rows.current[i]=el;}}>
          <b>{entry.satellite_received_at?'葵花九号 · 热红外':entry.camera_name||sourceLabels[entry.source]||entry.source}</b>
          {entry.camera_received_at?<small><CameraTimes entry={entry}/></small>:
            <time>{entry.satellite_received_at?'观测 ':''}{displayTime(entry.observed_at)}</time>}
          <span>{entry.frame?cameraSummary(entry.summary):entry.summary}</span>
          <small>{[entry.use||verdictLabels[entry.verdict],entry.satellite_received_at?
            '接收 '+displayTime(entry.satellite_received_at)+' · JMA / NOAA':entry.mode,entry.daily&&'已纳入每日汇总',
            entry.triggered&&'关联告警',entry.received&&!entry.satellite_received_at&&!entry.camera_received_at&&'已接收'].filter(Boolean).join(' · ')}</small>
          {!locked&&!stale&&!busy&&!error&&requestJSON&&evidence.token&&entry.infrared?.key&&
            <IndustryInfrared key={JSON.stringify([base,taskVersion,evidence.token,entry.infrared.key,entry.observed_at])}
              name="事件观测" point={entry.infrared} observedAt={entry.observed_at}
              path={base+'/infrared/'+encodeURIComponent(entry.infrared.key)} requestJSON={requestJSON}
              taskBase={base} taskId={taskId} taskVersion={taskVersion} evidenceToken={evidence.token}/>}
        </div>)}
      </div>
    </details>}
    {needsReview&&<label className="ia-inline ia-option">
      <input type="checkbox" checked={reviewed} disabled={stale||!!error||busy||locked} onChange={e=>confirm(e.target.checked)}/>
      已核对{evidence.conflict?'有分歧的观测':'最新材料'}
    </label>}
  </section>;
}

export function IncidentTrail({alert}){
  if(!alert?.timeline?.length)return null;
  return <details className="ia-incident-trail">
    <summary>响应记录</summary>
    {alert.timeline.map((item,i)=><div key={i}>
      <span>{item.label}{item.role&&' · '+item.role}</span><time dateTime={item.at}>{exactTime(item.at)}</time>
    </div>)}
  </details>;
}
