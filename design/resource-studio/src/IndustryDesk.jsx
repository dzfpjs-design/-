import React, {useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState} from 'react';
import {safePerson, roleName} from './industry-display.mjs';
import {FlowPath, completedStepIds, targetFor} from './HandlingPreview';
import {AircraftReview, Coordination, FindingEditor, Findings, readyToSubmit} from './IndustryCoordination';
import {IncidentBell, AckStatus, CameraTimes, cameraSummary, IncidentTrail, IncidentEvidence, useIncident} from './IndustryIncident';
import BeforeAlarm from './IndustryBeforeAlarm';
import {AlarmHistory} from './IndustryHintHistory';
import IndustryCameraPair, {DispatchGroup} from './IndustryCameraPair';
import {AreaContext,AreaOrigin,AreaFollowups,useAreaDispatch} from './IndustryAreaDispatch';
import IndustryNeighborViews from './IndustryNeighborViews';
import IndustryDispatch, {DispatchInbox} from './IndustryDispatch';
import HeatReview from './IndustryHeatReview';
import SmokeReview from './IndustrySmokeReview';
import IndustryPermits from './IndustryPermits';
import {ObjectChoice, ObjectPanel} from './IndustryObject';
import References from './IndustryReferences';
import IndustryRisk from './IndustryRisk';
import AgentManagement from './IndustryMonitoring';
import './industry-desk.css';
import './industry-smoke-regions.css';
import './industry-camera-views.css';
import IndustryScene from './IndustryScene.jsx';
import IndustryImprovement from './IndustryImprovement.jsx';
import {useLocalDraft,discardDraft} from './IndustryLocalDraft.jsx';
import {Directory, Due, Entry, RecordFields, Related} from './ForestWorkspace';

const stamp = (str,precise=false) => str ? new Date(str).toLocaleString('zh-CN', {
  timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false,
  ...(precise?{second:'2-digit'}:{})
}) : '';
const status = {pending:'待签收', in_progress:'办理中', completed:'已归档'};
function permittedApp(item,account){
  if(!item||account.role==='admin'||!item.businesses?.some(b=>b.sheet?.code==='wildlife'))return item;
  return {...item,businesses:item.businesses.filter(b=>b.sheet?.code!=='wildlife'||b.steps.some(s=>
    (s.agent!=='人工确认'&&item.execution==='agents'&&!s.support_role?
      item.supervisor_id:item.roles?.[s.support_role||s.role]?.user_id)===account.user_id))};
}
const getBusiness = (app, task) => app.businesses.find(b=>b.key===task.business_key);
const getStep = (app, task) => getBusiness(app,task)?.steps.find(s=>s.id===task.current_step_id);
const agentStep=(app,step)=>app.execution==='agents'&&!!step?.agent&&step.agent!=='人工确认';
function owner(app,step,support=false){
  if(!step)return '';
  if(agentStep(app,step)&&!support)return step.agent;
  const role=support?step.support_role||'管理员':step.role;
  const member=app.roles?.[role];
  return [role,safePerson(member?.display_name||member?.username)].filter(Boolean).join(' · ');
}
const progressError='暂时无法更新办理进度，请刷新。';
const automaticStatus={queued:'等待办理',running:'自动办理中',needs_input:'待补资料',failed:'办理未完成',paused:'已暂停',complete:'已办理'};
function correctionOf(task){
  const last=task.history?.at(-1);
  return last?.returned_to&&last.returned_to===task.current_step_id?last:null;
}
const statusOf=t=>correctionOf(t)?(t.status==='pending'?'待签收补证':'补证中'):automaticStatus[t.automation?.state]||status[t.status];
function AgentProgress({operation,locked,retry}){
  const {state,message,missing,can_retry}=operation;
  const blocked=['failed','needs_input'].includes(state);
  const title=automaticStatus[state]||'请刷新任务';
  return <div className={blocked?'ia-warn':'ia-route'} role={state==='failed'?'alert':'status'}>
    <strong>{title}</strong>{message&&message!==title&&<span> · {message}</span>}
    {!!missing?.length&&<div>待补充　{missing.join('、')}</div>}
    {state==='failed'&&can_retry&&<button type="button" disabled={locked} onClick={retry}>重新办理</button>}
  </div>;
}
const pagePath=(path,query)=>{
  const params=new URLSearchParams({bucket:query.bucket,offset:query.offset,limit:20});
  if(query.businessKey)params.set('business_key',query.businessKey);
  return path+'/tasks?'+params;
};
const emptyDraft = task => ({...(task.answers?{answers:task.answers}:{}),...(task.coordination?{findings:task.findings||{}}:{}),note:task.note||'',condition_met:task.condition_met??null,attachment_ids:task.attachment_ids||[]});
const uuid = /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/;
const readLocal = key => {
  try {return JSON.parse(sessionStorage.getItem(key)||'null');}catch{return null;}
};
function persist(key,data){
  if(!data)sessionStorage.removeItem(key);
  else {
    const value=JSON.stringify(data);
    sessionStorage.setItem(key,value);
    if(sessionStorage.getItem(key)!==value)throw Error('本页暂存失败，请保持页面打开。');
  }
}
function useSafeLeave(onRegisterGuard,locked,onBlock) {
  const ref=useRef(locked);
  ref.current=locked;
  useEffect(()=>{
    function warn(e){if(ref.current){e.preventDefault();e.returnValue='';}}
    const guard=async()=>{
      if(ref.current){onBlock();return false;}
      return true;
    };
    onRegisterGuard(guard);
    window.addEventListener('beforeunload',warn);
    return ()=>{window.removeEventListener('beforeunload',warn);onRegisterGuard(null);};
  },[]);
  return ()=>{ref.current=false;};
}

function pictureZone([l,t,r,b]){
  const x=(l+r)/2,y=(t+b)/2;
  const horizontal=x<1/3?'左':x>2/3?'右':'';
  const vertical=y<1/3?'上':y>2/3?'下':'';
  return '画面'+(horizontal&&vertical?horizontal+vertical+'方':
    horizontal?horizontal+'侧':vertical?vertical+'方':'中部');
}

function AlarmThumbnail({src,label,regions,failed,onLoaded,neighbor,renderOverlay}){
  const [size,measure]=useState(null);
  return <>
    <img src={src} alt={label} onError={failed} onLoad={e=>{
      const img=e.currentTarget;
      measure([img.naturalWidth,img.naturalHeight]);
      onLoaded?.(e);
    }}/>
    {size&&renderOverlay?.(src,size)}
    {size&&regions.length>0&&<svg className="ia-thumb-regions" aria-hidden="true"
        viewBox={`0 0 ${size[0]} ${size[1]}`} preserveAspectRatio="xMidYMid meet">
      {neighbor&&regions.map(({box:[l,t,r,b]},i)=>{
        const unit=Math.min(...size);
        if(Math.max((r-l)*size[0],(b-t)*size[1])>unit*.12)return null;
        return <circle key={'focus'+i} cx={(l+r)*size[0]/2} cy={(t+b)*size[1]/2}
          r={unit*.09} stroke="white" strokeWidth="1.5" vectorEffect="non-scaling-stroke"/>;
      })}
      {regions.map(({kind,box:[l,t,r,b]},i)=>
        <rect key={i} data-kind={kind} x={l*size[0]} y={t*size[1]}
          width={(r-l)*size[0]} height={(b-t)*size[1]} vectorEffect="non-scaling-stroke"/>)}
    </svg>}
  </>;
}

function Photo({url,requestFile,onRemove,locked,label='现场照片',smoke,markThumbnail=false,renderPreview:custom,onLoaded,onUnavailable,neighbor=false,onImageState,primaryLabel,initialFocus=null,areaAction,renderOverlay,renderInline}){
  const regions=smokeRegions(smoke,neighbor);
  const renderPreview=custom||(regions.length?props=><SmokePreview key={props.src} {...props} regions={regions}
    {...{neighbor,primaryLabel,initialFocus,areaAction}}/>:null);
  const [src,setSrc]=useState(''),[attempt,retry]=useState(0),[failed,fail]=useState(false);
  const modal=useRef(null);
  const [preview,openPreview]=useState(false);
  function close(){
    modal.current.close();
    if(renderPreview)openPreview(false);
  }
  useEffect(()=>{
    let ok=true,objectURL;
    const ctrl=new AbortController();
    fail(false);setSrc('');onImageState?.('loading');
    requestFile(url,{signal:ctrl.signal,cache:'no-store'}).then(res=>res.blob()).then(blob=>{
      if(ok){objectURL=URL.createObjectURL(blob);setSrc(objectURL);}
    }).catch(e=>{
      if(!ok)return;
      fail(true);onImageState?.('failed');
      if([401,403,404].includes(e?.status))onUnavailable?.(e.status);
    });
    return ()=>{ok=false;ctrl.abort();if(objectURL)URL.revokeObjectURL(objectURL);};
  },[url,requestFile,attempt,onUnavailable,onImageState]);
  function decoded(event){onImageState?.('ready');onLoaded?.(event);}
  function unreadable(){fail(true);onImageState?.('failed');}
  if(renderInline)return failed?<button type="button" onClick={()=>retry(attempt+1)}>重试查看</button>:
    src?renderInline({src,label,onError:unreadable}):<span role="status">读取中…</span>;
  return <div className="ia-photo">
    {markThumbnail&&regions.length>0&&src&&!failed&&!custom&&
      <strong className="ia-photo-zone">{primaryLabel && primaryLabel+' · '}{regions[1]?.kind==='primary'?'多处疑似烟雾':pictureZone(regions[0].box)}</strong>}
    {failed?<button type="button" onClick={()=>retry(attempt+1)}>重试查看</button>:src?
      <button type="button" className="ia-thumb" onClick={()=>{
        if(renderPreview)openPreview(true);
        modal.current.showModal();
      }} aria-label={'放大查看'+label}>
        {(markThumbnail&&regions.length>0)||renderOverlay?
          <AlarmThumbnail key={src} {...{src,label,regions,neighbor,renderOverlay}} onLoaded={decoded} failed={unreadable}/>:
          <img src={src} alt={label} onLoad={decoded} onError={unreadable}/>}
      </button>:<span>读取中…</span>}
    {onRemove&&<button disabled={locked} onClick={onRemove}>移除</button>}
    <dialog ref={modal} aria-label={label+'大图'} onCancel={e=>e.stopPropagation()}
      onClose={renderPreview?e=>{if(!e.currentTarget.open)openPreview(false);}:undefined}>
      <button type="button" onClick={close}>关闭大图</button>
      {src&&(renderPreview?preview&&renderPreview({src,label,close}):<img src={src} alt={label+'大图'}/>)}
    </dialog>
  </div>;
}
function smokeRegions(value,neighbor=false){
  if(!Array.isArray(value)||!value.length||value.length>5)return [];
  const result=[];
  for(const region of value){
    if(region?.kind==='secondary'){
      if((!result.length&&!neighbor)||region!==value.at(-1))return [];
    }else if(region?.kind!=='primary'||result.length>=4)return [];
    const box=region?.box;
    if(!Array.isArray(box)||box.length!==4||!box.every(Number.isFinite))return [];
    const [l,t,r,b]=box;
    if(!(0<=l&&l<r&&r<=1&&0<=t&&t<b&&b<=1))return [];
    if(result.some(item=>box.every((x,i)=>x===item.box[i])))return [];
    result.push(region);
  }
  return result;
}

function smokeView(region){
  if(!region)return {scale:1,x:0,y:0};
  const [l,t,r,b]=region.box;
  const size=Math.max(r-l,b-t);
  const scale=Math.min(9,(1+size)/(2*size));
  const shift=mid=>Math.max(1-scale,Math.min(0,.5-mid*scale));
  return {scale,x:shift((l+r)/2),y:shift((t+b)/2)};
}

function SmokePreview({src,label,regions,neighbor,primaryLabel='报警位置',initialFocus,areaAction,close}){
  const [ratio,setRatio]=useState(null);
  const [marked,mark]=useState(true);
  const [state,setState]=useState('loading');
  const [focus,choose]=useState(initialFocus);
  const selected=regions[focus];
  const numbered=regions[1]?.kind==='primary';
  const {scale,x,y}=smokeView(selected);
  const pct=n=>n*100+'%';
  return <>
    <button type="button" className="ia-smoke-toggle" aria-pressed={marked} disabled={state!=='ready'}
      onClick={()=>mark(!marked)}>{marked?'隐藏标记':'显示标记'}</button>
    {selected&&<button type="button" className="ia-smoke-reset" onClick={()=>choose(null)}>恢复全图</button>}
    {state==='failed'?<p role="status">画面读取失败。 <button type="button" onClick={()=>setState('loading')}>
      重试查看</button></p>:<div className="ia-smoke-map">
      <img src={src} alt={label+'大图'} onLoad={({currentTarget:img})=>{
        setRatio(img.naturalWidth/img.naturalHeight);
        setState('ready');
      }} onError={()=>setState('failed')}
        style={{'--photo-ratio':ratio,transform:selected?'translate('+pct(x)+','+pct(y)+') scale('+scale+')':undefined}}/>
      {state==='ready'&&marked&&regions.map(({kind,box:[l,t,r,b]},i)=>
        <span className="ia-smoke-box" key={i} data-kind={kind}
          data-number={numbered&&kind==='primary'?i+1:undefined}
          data-side={x+scale*l>.5?'left':'right'} aria-hidden="true"
          style={{left:pct(x+scale*l),top:pct(y+scale*t),width:pct(scale*(r-l)),height:pct(scale*(b-t))}}/>)}
    </div>}
    {state==='ready'&&<div className="ia-smoke-legend">
      {regions.map(({kind},i)=><button type="button" key={i} data-kind={kind} aria-pressed={focus===i}
        onClick={()=>choose(focus===i?null:i)}>
        {neighbor?'疑点位置':kind==='primary'?(numbered?(i===initialFocus?'核查位置':primaryLabel)+' '+(i+1):primaryLabel):'另一处疑点'}</button>)}
    </div>}
    {state==='ready'&&marked&&selected?.kind==='primary'&&areaAction?.(focus+1,close)}
  </>;
}

function CameraObservation({current,base,requestFile,requestJSON,peer=false,endpoint,children,frameRef}){
  const url=base+'/frames/'+current.frame;
  const regions=smokeRegions(current.smoke_regions);
  const primary=regions.length===1&&regions[0].kind==='primary'?regions[0]:null;
  const area=useAreaDispatch(current,regions);
  const label=endpoint||(current.supplement?'补拍画面':peer?'对照画面':'摄像头画面');
  const title=endpoint||(current.delayed?'延迟报警 · 历史画面':current.origin?'首次报警画面':
    current.supplement?(current.triggered?'补拍画面 · 关联告警':'补拍画面'):current.triggered?'报警画面':'摄像头画面');
  return <div className="ia-camera-frame" data-view={current.origin?'origin':current.supplement?'supplement':'other'}
    ref={frameRef} tabIndex={-1} data-review-frame={current.frame}>
    <Photo key={url} url={url} requestFile={requestFile} label={label}
      smoke={regions} markThumbnail areaAction={area.action}/>
    <div>
      <b>{title}</b>
      {current.camera_name&&<span className="ia-camera-name">{current.camera_name}</span>}
      {regions.length>1&&<small className="ia-smoke-count">画面标有 {regions.length} 处</small>}
      <small>{current.camera_received_at?<CameraTimes entry={current}/>:<time dateTime={current.observed_at}>{stamp(current.observed_at,true)}</time>}</small>
      {current.review_only&&<small className="ia-camera-issue">{current.review_only}</small>}
      <span>{cameraSummary(current.summary)}</span>
      {current.assessment&&<small>{current.assessment}</small>}
      {current.basis&&<small>{current.basis}</small>}
      {area.list}
      {!peer&&current.can_compare_days===true&&primary&&typeof requestJSON==='function'&&
        <AlarmHistory current={url} at={current.observed_at} box={primary.box} {...{requestJSON,requestFile,stamp}}/>}
      {!peer&&<BeforeAlarm key={url} {...{current,url,regions,requestFile,requestJSON}}/>}
      {children}
    </div>
  </div>;
}

function frameGap(origin,other){
  const ms=Math.abs(Date.parse(other.observed_at)-Date.parse(origin.observed_at));
  if(!Number.isFinite(ms))return '';
  if(!ms)return '同一时刻拍摄';
  if(ms<1000)return '拍摄相隔不足 1 秒';
  const seconds=Math.round(ms/1000);
  return '拍摄相隔 '+(seconds>=60?Math.floor(seconds/60)+' 分 ':'')+(seconds%60?seconds%60+' 秒':'');
}

function SameCameraViews({first,latest,sequence,current,base,requestFile,requestJSON,controls,frameRef}){
  const [compared,compare]=useState('');
  // A new arrival must not replace the image currently under inspection.
  const index=sequence.findIndex(item=>item.frame===compared);
  const comparing=index>0;
  const action=useRef(null),restoreFocus=useRef(false);
  useEffect(()=>{
    if(restoreFocus.current)action.current?.focus({preventScroll:true});
    restoreFocus.current=false;
  },[comparing]);
  const toggle=<button type="button" ref={action} className="ia-compare-toggle" onClick={()=>{
    restoreFocus.current=true;
    compare(comparing?'':latest.frame);
  }}>{comparing?'返回逐张查看':'首末对照'}</button>;
  if(!comparing)return <CameraObservation {...{current,base,requestFile,requestJSON,frameRef}}>
    <div className="ia-camera-browse">{controls}{toggle}</div>
  </CameraObservation>;
  const selected=sequence[index],last=selected===latest;
  const go=offset=>compare(sequence[index+offset].frame);
  return <section className="ia-camera-views ia-camera-ends" aria-label="首末对照">
    <div className="ia-bar">
      <b>{last?'首末对照':'前后对照'}</b>
      <small aria-live="polite">{frameGap(first,selected)}</small>
      {toggle}
    </div>
    <div className="ia-camera-columns">
      <CameraObservation current={first} endpoint="首次报警画面" {...{base,requestFile,requestJSON}}/>
      <CameraObservation current={selected} endpoint={last?'最新报警画面':'第 '+(index+1)+' 张报警画面'}
        {...{base,requestFile,requestJSON}}/>
    </div>
    {sequence.length>2&&<div className="ia-compare-steps" role="group" aria-label="切换对照画面">
      <button type="button" disabled={index<=1} onClick={()=>go(-1)}>上一张</button>
      <span aria-live="polite">{index+1} / {sequence.length}</span>
      <button type="button" disabled={last} onClick={()=>go(1)}>下一张</button>
      <button type="button" disabled={last} onClick={()=>compare(latest.frame)}>最新</button>
    </div>}
  </section>;
}

function CameraFrames({incident,base,requestFile,requestJSON}){
  if(!requestFile||incident.stale||incident.error)return null;
  const evidence=incident.evidence;
  const waiting=evidence?.supplement_waiting;
  const status=Number.isInteger(waiting)&&waiting>0?
    <small className="ia-camera-wait" role="status">{waiting} 个机位等待重新补拍</small>:null;
  // Only task-bound supplements are eligible for the automatic comparison.
  const seen=new Set();
  // Earlier poll photos may be viewed under their original authorization.
  // Keep them out of the automatic comparison with a requested supplement.
  const earlier=(evidence?.previous_alarms||[]).map(item=>({...item,historical:true}));
  const frames=[...(evidence?.items||[]),...(evidence?.late_frames||[]),...earlier]
    .filter(item=>item.frame&&uuid.test(item.frame))
    .sort((a,b)=>Number(!!b.origin)-Number(!!a.origin)
      ||Number(!!b.supplement)-Number(!!a.supplement)
      ||(a.supplement&&(Number(!!a.picture_issue)-Number(!!b.picture_issue)
        ||Date.parse(b.observed_at)-Date.parse(a.observed_at)))
      ||Number(!!b.triggered)-Number(!!a.triggered)
      ||Number(!!b.delayed)-Number(!!a.delayed)
      ||Number(b.coverage==='inside')-Number(a.coverage==='inside')
      ||(a.triggered&&b.triggered&&!a.supplement&&Date.parse(a.observed_at)-Date.parse(b.observed_at)))
    .filter(item=>{
      if(seen.has(item.frame))return false;
      seen.add(item.frame);
      return true;
    });
  if(!frames.length)return status;
  return <CameraBrowser {...{frames,status,base,requestFile,requestJSON}} viewer={incident.frameViewer}/>;
}

function CameraBrowser({frames,status,base,requestFile,requestJSON,viewer}){
  const [target,select]=useState('');
  const [request,seek]=useState(null);
  const frameRef=useRef(null), originRef=useRef(null);
  const origin=!frames[0].historical&&frames[0].origin&&frames.some(item=>item.supplement&&!item.origin)?frames[0]:null;
  // Resolve against the authorized gallery, never an arbitrary incoming URL.
  useImperativeHandle(viewer,()=>frame=>{
    if(!frames.some(item=>item.frame===frame))return false;
    if(origin?.frame!==frame)select(frame);
    seek(last=>({frame,serial:(last?.serial||0)+1}));
    return true;
  });
  useLayoutEffect(()=>{
    if(!request)return;
    const node=[originRef.current,frameRef.current].find(el=>el?.dataset.reviewFrame===request.frame);
    node?.focus({preventScroll:true});
    node?.scrollIntoView({block:'center'});
  },[request]);
  const earlier=frames.some(item=>item.historical);
  const choices=origin?frames.slice(1):frames;
  const selected=choices.findIndex(r=>r.frame===target);
  const newest=earlier?choices.findIndex(r=>!r.historical&&r.same_camera_pair&&!r.origin):-1;
  const fallback=earlier?choices.findIndex(r=>!r.historical):0;
  const index=selected>=0?selected:newest>=0?newest:Math.max(0,fallback);
  const current=choices[index];
  const controls=choices.length>1&&<div className="ia-actions">
    <button type="button" aria-label="上一张观测画面" disabled={!index} onClick={()=>select(choices[index-1].frame)}>‹</button>
    <small>{index+1} / {choices.length}</small>
    <button type="button" aria-label="下一张观测画面" disabled={index+1===choices.length} onClick={()=>select(choices[index+1].frame)}>›</button>
  </div>;
  if(!origin){
    // Only the server can establish that these two alarms share a camera view.
    const marked=frames.filter(item=>item.same_camera_pair===true);
    const first=marked.find(item=>item.origin===true);
    const latest=marked.find(item=>!item.origin);
    const sequence=frames.filter(item=>Number.isInteger(item.same_camera_order))
      .sort((a,b)=>a.same_camera_order-b.same_camera_order);
    const pair=marked.length===2&&first&&latest&&first.frame!==latest.frame
      &&sequence[0]===first&&sequence.at(-1)===latest
      &&sequence.every((item,i)=>item.same_camera_order===i+1&&item.triggered&&!item.delayed)
      &&!frames.some(item=>item.supplement);
    return <>
      {pair?<SameCameraViews key={base+'/'+first.frame+'/'+(request?.serial||0)}
        {...{first,latest,sequence,current,base,requestFile,requestJSON,controls,frameRef}}/>:
        <CameraObservation {...{current,base,requestFile,requestJSON,frameRef}}>{controls}</CameraObservation>}
      {status}
    </>;
  }
  return <section className="ia-camera-views" aria-label="多机位对照">
    <div className="ia-bar">
      <b>多机位对照</b>
      <small aria-live="polite">{frameGap(origin,current)}</small>
      {controls}
    </div>
    <div className="ia-camera-columns">
      <CameraObservation current={origin} frameRef={originRef} {...{base,requestFile,requestJSON}}/>
      <CameraObservation {...{current,base,requestFile,frameRef}} peer/>
    </div>
    {status}
  </section>;
}

function Photos({ids,base,requestFile,onRemove,locked}){
  return ids?.length?<div className="ia-photos">{ids.map(id=><Photo key={id} url={base+'/photos/'+id}
    {...{requestFile,locked}} onRemove={onRemove?()=>onRemove(id):null}/>)}</div>:null;
}

function StartTask({app,scope,path,requestJSON,businessKey,onCancel,submit,locked,parent,setDirty}){
  const defaultBiz=app.businesses.find(b=>b.key===businessKey)||app.businesses[0];
  const defaults=b=>({urgent:['smoke','response'].includes(b.sheet?.code),coordinated:b.sheet?.code==='smoke'&&!!app.coordination?.[b.key]});
  const key=scope+':new:'+businessKey+(parent?':'+parent.id:'');
  const [values,setValues]=useState(()=>readLocal(key)||{
    business_key:defaultBiz.key,subject:parent?.subject||'',title:parent?defaultBiz.name+' · '+parent.subject.slice(0,160):'',description:'',
    ...(parent?{parent_id:parent.id}:{}),...(defaultBiz.sheet?defaults(defaultBiz):{urgent:false})
  });
  const [error,setError]=useState('');
  const selected=app.businesses.find(b=>b.key===values.business_key);
  const smoke=!!(selected?.sheet?.code==='smoke'&&app.coordination?.[selected.key]&&app.execution==='agents');
  const patch=changes=>{
    const next={...values,...changes};setValues(next);
    try{persist(key,next);setDirty(false);setError('');}
    catch{setDirty(true);setError('暂存失败，请保留此页。');}
  };
  const canSend=!!(selected&&values.subject.trim()&&values.title.trim());
  return <form className="ia-card ia-new" onSubmit={e=>{e.preventDefault();if(canSend)submit({...values,...(smoke?{urgent:true,coordinated:true}:{}),...(app.release_id?{release_id:app.release_id}:{})},key);}}>
    <h2>{parent?'发起关联任务':'发起任务'}</h2>
    {parent&&<p className="ia-route">来源 · {parent.title}</p>}
    <fieldset disabled={locked}>
      <label>办理业务<select disabled={!!parent} value={values.business_key} onChange={e=>{
        const b=app.businesses.find(v=>v.key===e.target.value);
        patch({business_key:e.target.value,object_ref:undefined,...(b.sheet?defaults(b):{coordinated:false})});
      }}>
        {app.businesses.map(b=><option key={b.key} value={b.key}>{b.name}</option>)}</select></label>
      {selected?.customized&&<small>此流程的步骤顺序或分支已自定义，按修改后的流程填写办理记录。</small>}
      <label className="ia-subject">任务名称<input value={values.title} maxLength={300} onChange={e=>patch({title:e.target.value})} required/></label>
      <label className="ia-subject">涉及对象或地点<input value={values.subject} maxLength={300} onChange={e=>patch({subject:e.target.value,object_ref:undefined})} required/></label>
      {app.execution==='agents'&&selected?.sheet&&!parent&&!smoke&&
        <ObjectChoice base={path} code={selected.sheet.code} {...{requestJSON,values,patch}}/>}
      <label>情况说明<textarea placeholder={app.execution==='agents'?'可按每行一项填写，如“发现地点：北坡”':undefined} value={values.description} maxLength={5000} rows={3} onChange={e=>patch({description:e.target.value})}/></label>
      {smoke?<div className="ia-report-type"><em>紧急</em>同一地点近期的烟雾上报将优先补入已有事件。</div>:
      <div className="ia-flags"><label className="ia-inline"><input type="checkbox" checked={values.urgent} onChange={e=>patch({urgent:e.target.checked})}/>紧急，优先处理</label>
      {app.coordination?.[selected?.key]&&<label className="ia-inline ia-option">
        <input type="checkbox" checked={!!values.coordinated} onChange={e=>patch({coordinated:e.target.checked})}/>
        协同核查
      </label>}</div>}
      {selected&&<div className="ia-route">交给 {owner(app,selected.steps[0])} {agentStep(app,selected.steps[0])?'办理':'签收'}</div>}
      {error&&<p role="alert">{error}</p>}
      <div className="ia-actions"><button type="button" onClick={onCancel}>{parent?'返回原任务':'返回清单'}</button>
        <button type="submit" className="ia-primary" disabled={!canSend}>发起并查看</button></div>
    </fieldset>
  </form>;
}

function CaseList({app,account,items,more,offset,bucket,businessKey,loading,change,open,management}){
  return <section className="ia-card ia-list">
    <div className="ia-bar">
      <div className="ia-filters" aria-label="任务范围">
        {[['all','全部'],['mine','待我办理'],['open','未办结'],['completed','已归档']].map(([id,name])=>
          <button key={id} disabled={loading} aria-pressed={bucket===id} onClick={()=>change({bucket:id})}>{name}</button>)}
      </div>
      <div className="ia-actions">{management}<select aria-label="筛选业务" value={businessKey} disabled={loading} onChange={e=>change({businessKey:e.target.value})}>
        <option value="">全部业务</option>{app.businesses.map(b=><option key={b.key} value={b.key}>{b.name}</option>)}
      </select></div>
    </div>
    {loading?<p role="status">正在读取任务…</p>:items.length===0?<div className="ia-empty">
      <h3>{bucket==='mine'?'暂无需要你办理的任务':bucket==='completed'?'暂无已归档任务':'暂无任务'}</h3>
    </div>:<div className="ia-rows">
      {items.map(t=>{
        const previous=t.release_id&&t.release_id!==app.release_id;
        const step=previous?null:getStep(app,t),biz=previous?null:getBusiness(app,t);
        const secondary=t.dispatch_group?.role==='secondary';
        return <button key={t.id} className="ia-row" onClick={()=>open(t.id)}>
          <span><strong>{!secondary&&t.urgent&&t.status!=='completed'&&<em>紧急</em>}{t.title}</strong>
            <small>{t.subject} · {t.business_name||biz?.name}{previous?' · 第 '+t.release_number+' 版':''}</small></span>
          {secondary?<><span><b>已合并处置</b><small>随主任务办理</small></span>
            <span><b>查看报警</b><small>{stamp(t.created_at)}</small></span></>:<>
          <span><b>{t.current_step_name||step?.name||'流程结束'}</b><small>{step?owner(app,step):t.current_step_id?safePerson(t.owner_name):'已办理 '+completedStepIds(t.history).size+' 步'}</small></span>
          <span><b className={t.can_handle?'ia-mine':''}>{correctionOf(t)?statusOf(t):t.automation?
            (t.can_handle&&t.automation.state==='needs_input'?'待我补充':statusOf(t)):
            t.can_handle?(t.status==='pending'?'待我签收':'由我办理'):status[t.status]}</b>
            {t.alert?.waiting?<AckStatus alert={t.alert}/>:<small>{stamp(t.created_at)}</small>}<Due task={t}/></span></>}<span aria-hidden="true">›</span>
        </button>;
      })}
    </div>}
    {!!(offset||more)&&<div className="ia-actions"><button disabled={loading||!offset} onClick={()=>change({offset:offset-20})}>上一页</button>
      第 {1+offset/20} 页 <button disabled={loading||!more} onClick={()=>change({offset:offset+20})}>下一页</button></div>}
  </section>;
}

function OriginNote({task}){
  const text=task.description||'';
  if(!text)return null;
  const match=task.urgent&&['','单独核查 · ','再次报警 · '].some(
    prefix=>task.title===(prefix+'疑似烟雾 · '+task.subject).slice(0,300))&&
    /^((?:摄像头|传感器|遥感影像|现场|观测点)：[^\n]+) · (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))$/.exec(text);
  if(!match||!Number.isFinite(Date.parse(match[2])))return <p>{text}</p>;
  const observed=new Date(match[2]).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',dateStyle:'long',timeStyle:'medium',hour12:false});
  return <><p>{match[1]}</p><small>观测时间　<time dateTime={match[2]}>{observed}</time></small></>;
}

function ReviewNote({record}){
  const marker='原核查记录　';
  const note=record.agent==='数据管理智能体'
    ?(record.note||'').replace(/^(关联对象 \d+ 个，资料缺口 \d+ 处，)冲突 (\d+) 处。$/m,'$1档案内冲突 $2 处。')
    :record.note;
  const lines=(note||'').split('\n');
  if(!['数据管理智能体','业务智能体'].includes(record.agent)||!lines[0].startsWith('待复核')||!lines[1]?.startsWith(marker))
    return <p>{note}</p>;
  return <><p>{[lines[0],...lines.slice(2)].join('\n')}</p>
    <details><summary>原核查记录</summary><p>{lines[1].slice(marker.length)}</p></details></>;
}

const fireLabels = {recheck:'派人复查',respond:'转应急处置',exclude:'排除并归档',finish:'确认处置完成'};
function Timeline({task,biz,base,requestFile}){
  return <div className="ia-card ia-history">
    <h3>办理记录</h3>
    {[...task.history].reverse().map((r,i)=>{
      const s=biz.steps.find(s=>s.id===r.step_id);
      const to=r.returned_to&&biz.steps.find(step=>step.id===r.returned_to);
      return <article key={task.history.length-1-i}>
        <b>{fireLabels[r.fire_action]||(r.fire_review?'现场复查反馈':s?.name)}</b>{r.returned_to&&<strong className="ia-returned">退回补证{to?' · '+to.name:''}</strong>}
        <small>{r.agent&&r.agent!=='人工确认'?r.agent:
          [r.role,safePerson(r.display_name||r.username),r.accepted_at&&stamp(r.accepted_at)+' 签收'].filter(Boolean).join(' · ')} · {stamp(r.completed_at)} {r.returned_to?'退回':'完成'}</small>
        {r.improvement?.advice&&<p className="fx-reminder">核对提醒 · {r.improvement.advice}</p>}
        <Findings values={r.findings}/><ReviewNote record={r}/><RecordFields biz={biz} item={r}/>
        {s?.condition&&r.condition_met!=null&&<p>{s.condition} · {r.condition_met?'满足':'不满足'}</p>}
        <Photos ids={r.attachment_ids} {...{base,requestFile}}/>
      </article>;
    })}
    <article><b>任务发起</b><small>{stamp(task.created_at)}</small><p>{task.subject}</p><OriginNote task={task}/></article>
  </div>;
}

function CaseDetail({app,task,scope,refresh,base,requestFile,requestJSON,locked,send,uploading,back,open,create,changed,setDirty,setError,deny,recheck,dispatchChanged}){
  const biz=getBusiness(app,task),step=getStep(app,task);
  const currentOrigin=task.object_record?.origin_token||null;
  const initial={...emptyDraft(task),...(task.draft_basis||(
    currentOrigin?{origin_token:currentOrigin}:{}))};
  const [continuing,setContinue]=useState(false);
  const parallel=app.execution==='agents'&&task.coordination?.stage==='dispatch'&&!task.automation;
  const field=parallel&&biz.steps.find(s=>app.coordination?.[biz.key]?.[s.id]==='field');
  const key=[scope,task.id,task.current_step_id,task.version].join(':');
  const [draft,setDraft]=useState(()=>task.can_handle&&task.status==='in_progress'?readLocal(key)||initial:initial);
  const local=useLocalDraft({task,id:key,base,requestJSON,draft,setDraft});
  const reminders=[];
  for(const receipt of [...task.history].reverse()){
    if(!receipt.agent||receipt.agent==='人工确认')break;
    if(receipt.improvement?.advice)reminders.unshift(receipt.improvement.advice);
  }
  const changedOrigin=(draft.origin_token||null)!==currentOrigin;
  const dirty=!!local.photo||JSON.stringify(initial)!==JSON.stringify(draft);
  const incident=useIncident({task,base,requestJSON,locked,deny,recheck,dirty,refreshTask:refresh});
  useEffect(()=>{setDirty(dirty);},[dirty,setDirty]);
  const act=(action,body=draft)=>send({step_id:step.id,version:task.version,action,
    ...(action==='accept'?{}:body),
    ...(action==='advance'&&continuing?{continue_field:true}:{}),
    ...(action==='advance'&&incident.token?{evidence_token:incident.token}:{})
  },key);
  const patch=changes=>{
    const next={...draft,...changes};setDraft(next);changed();
    try{if(task.draft_cache)local.save(next);else persist(key,next);}catch{setError('无法暂存编辑，请点击“保存草稿”后再离开。');}
    return next;
  };
  async function upload(file){
    if(!file||locked)return;
    if(file.size>5*1024*1024||!['image/png','image/jpeg'].includes(file.type)){
      setError('请选择 5 MB 以内的 JPG 或 PNG 照片。');return;
    }
    const data=new FormData();data.append('file',file);
    uploading(true);setError('');
    try{
      const query=new URLSearchParams({step_id:step.id,version:task.version});
      const result=await requestJSON(base+'/photos?'+query,{method:'POST',body:data});
      if(!result||!uuid.test(result.id))throw Error('照片没有保存成功，请重试。');
      if(!draft.attachment_ids.includes(result.id)){
        const next=patch({attachment_ids:[...draft.attachment_ids,result.id]});
        if(local.photo)local.keep(null,next);
        await act('save',next);
      }else if(local.photo)local.keep(null);
    }catch(e){
      if(task.draft_cache&&(!e.status||e.status>=500)){
        local.keep(file);setError('照片上传未确认，请在网络恢复后补交。');
      }else setError(e.message);
    }finally{uploading(false);}
  }
  const [aircraftPending,hold]=useState(false);
  const [returning,setReturning]=useState(false);
  const finished=task.status==='completed',waiting=task.status==='pending';
  const secondary=incident.dispatchGroup?.role==='secondary';
  const group=incident.dispatchGroup&&<DispatchGroup group={incident.dispatchGroup} {...{task,requestJSON,requestFile,base,dirty,dispatchChanged,locked,open,deny,Photo}}/>;
  const cameras=<>
    {!incident.stale&&!incident.error&&requestFile&&incident.evidence?.area_origin&&
      <AreaOrigin origin={incident.evidence.area_origin} regions={smokeRegions(incident.evidence.area_origin.regions)}
        {...{base,requestFile,open,locked,Photo,stamp}}/>}
    {!incident.stale&&!incident.error&&
      <AreaFollowups items={incident.evidence?.area_followups} {...{open,locked}}/>}
    <AreaContext.Provider value={{incident,base,locked,open,scope,uploading,deny,requestFile}}>
      <CameraFrames {...{incident,base,requestFile,requestJSON}}/>
    </AreaContext.Provider>
    {!secondary&&!incident.stale&&!incident.error&&requestFile&&incident.evidence?.neighbor_views?.length>0&&
      <IndustryNeighborViews key={task.id} {...{incident,base,requestFile,requestJSON,locked,deny,finished,task}}
        setBusy={uploading} Photo={Photo} stamp={stamp}/>}
    {!incident.stale&&!incident.error&&requestFile&&incident.evidence?.camera_pairs?.length>0&&
      <IndustryCameraPair {...{incident,base,requestFile,requestJSON,locked,open,deny,finished,dispatchChanged,dirty}} taskId={task.id}
        subject={task.subject} Photo={Photo}/>}
  </>;
  if(secondary)return <>
    <div className="ia-case">
      <div className="ia-bar">
        <div><h2>{task.title}</h2><small>{task.subject} · {stamp(task.created_at,true)} 接警</small></div>
        <button disabled={locked} onClick={back}>返回任务清单</button>
      </div>
      {group}
    </div>
    <div className="ia-grid">
      <section className="ia-card ia-work">
        {cameras}
        <IncidentEvidence {...{incident,locked,base,requestFile,Photo}}/>
      </section>
      <div>
        <IncidentTrail alert={incident.alert}/>
        {!!task.history.length&&<Timeline {...{task,biz,base,requestFile}}/>}
      </div>
    </div>
  </>;
  const dest=step?targetFor(biz.steps,step,draft.condition_met===false):null;
  const form=biz.sheet?.fields[biz.steps.indexOf(step)];
  const operation=task.automation;
  const supplement=operation?.state==='needs_input';
  const correction=correctionOf(task);
  const fire=incident.evidence?.fire;
  const deciding=fire&&task.coordination?.stage==='decide';
  const reviewing=fire&&task.coordination?.stage==='field';
  const urgentAccept=incident.alert?.waiting&&waiting&&task.can_handle&&!operation&&!correction;
  const acceptButton=<button disabled={locked} className="ia-primary" onClick={()=>act('accept')}>{supplement?'签收并补充资料':correction?'签收补证任务':'签收任务'}</button>;
  const previous=(step?.independent_review||correction)&&task.history.slice().reverse().find(item=>
    !item.returned_to&&(correction?item.step_id===step.id:!item.agent||item.agent==='人工确认'));
  const sendBack=step?.independent_review&&task.can_handle&&task.status==='in_progress'&&task.return_to;
  const wrongBranch=correction&&dest?.id!==correction.step_id;
  const returnBlock=draft.attachment_ids.length?'退回前请先移除审核照片并保存草稿。':
    draft.condition_met!=null?'退回前请将分支条件改回“请选择”，再保存草稿。':
    task.attachment_ids?.length||task.condition_met!=null?'请先保存草稿，再退回补证。':'';
  const needsNote=!supplement||(!form?.length&&!step?.condition&&!['observe','field'].includes(task.coordination?.stage));
  const unanswered=!!step?.condition&&draft.condition_met==null;
  const quotes=Array.from(new Set([...(step?.citations||[]),...(biz.citations||[])].map(q=>q.quote).filter(Boolean)));
  return <>
    <div className="ia-case">
      <div className="ia-bar">
        <div><h2>{task.urgent&&!finished&&<em>紧急</em>}{task.title}</h2>
          <small>{biz.name} · {task.subject} · {statusOf(task)}{app.has_history?' · 第 '+task.release_number+' 版':''}</small><Due task={task}/><AckStatus alert={incident.alert}/></div>
        <button disabled={locked} onClick={back}>返回任务清单</button>
      </div>
      {group}
      <FlowPath steps={biz.steps} current={step} receipts={task.history}/>
    </div>
    <div className="ia-grid">
      <section className="ia-card ia-work">
        <AircraftReview receipt={incident.aircraft} {...{base,requestJSON,locked,deny}} reload={incident.reload}/>
        {finished?<><div className="ia-done">已归档</div><h3>最终办理结果</h3>
          <p>{task.history.at(-1)?.note}</p><small>{stamp(task.history.at(-1)?.completed_at)} · 已完成 {completedStepIds(task.history).size} 个步骤</small></>:<>
          <small>当前步骤 · {owner(app,step)}</small>
          {urgentAccept?<div className="ia-bar"><h3>{step.name}</h3>{acceptButton}</div>:<h3>{step.name}</h3>}
          {task.incident_evidence?.location_notice&&['intake','dispatch'].includes(task.coordination?.stage)&&
            <div className="ia-warn">{task.incident_evidence.location_notice}</div>}
          {step.purpose&&step.purpose!==step.name&&<p>{step.purpose}</p>}
          {fire&&!incident.stale&&!incident.error&&<div className="ia-fire-note">
            <div><b>{fire.title}</b><p>{fire.reason}</p></div>
            {fire.response_id&&<button type="button" disabled={locked} onClick={()=>open(fire.response_id)}>查看应急处置</button>}
          </div>}
          {cameras}
          <IncidentEvidence {...{incident,locked,base,requestFile,Photo}}/>
          {operation&&<AgentProgress operation={operation} locked={locked} retry={()=>act('retry',{})}/>}
          {correction&&<div className="ia-return-note" aria-label="退回原因">
            <b>{correction.role} · 退回补证</b><p>{correction.note}</p>
          </div>}
          {previous&&<div className="ia-review-basis" aria-label={correction?'上次提交的材料':'待审核材料'}>
            <div><b>{correction?'上次提交的材料':biz.steps.find(s=>s.id===previous.step_id)?.name||'上次办理'}</b>
              <small>{safePerson(previous.username)||previous.role} · {stamp(previous.completed_at)}</small>
              <ReviewNote record={previous}/>
              <RecordFields biz={biz} item={previous}/>
              <Findings values={previous.findings}/>
            </div>
            <Photos ids={previous.attachment_ids} {...{base,requestFile}}/>
          </div>}
          {operation&&!supplement?null:!task.can_handle?<div className="ia-route">{supplement?'资料补充':waiting?'等待签收':'正在办理'} · {owner(app,step,supplement)}
            {task.accepted_at&&<small>{stamp(task.accepted_at)} 已签收</small>}</div>:
          waiting?<>{!supplement&&<p>需提交　{step.output}</p>}{!urgentAccept&&acceptButton}</>:
          <fieldset disabled={locked||local.loading}>
            {reminders.map((text,i)=><p key={i} className="fx-reminder">核对提醒 · {text}</p>)}
            {local.info(locked,upload)}
            {returning&&sendBack?<div className="ia-confirm-return" role="group" aria-label="退回补证" onKeyDown={e=>{if(e.key==='Escape'&&!locked)setReturning(false);}}>
              <h3>退回给{sendBack.role}补证</h3>
              <p>{sendBack.name}</p>
              <label>退回原因（必填）
                <textarea autoFocus rows={3} required maxLength={5000} value={draft.note} aria-label="退回原因"
                  placeholder="请写明需要补充的材料和原因" onChange={e=>patch({note:e.target.value})}/>
              </label>
              {returnBlock&&<p role="alert">{returnBlock}</p>}
              <div className="ia-actions">
                <button disabled={locked} onClick={()=>setReturning(false)}>取消</button>
                <button disabled={locked||!!returnBlock||!draft.note.trim()} className="ia-primary"
                  onClick={()=>{setReturning(false);act('return',{note:draft.note});}}>确认退回</button>
              </div>
            </div>:<>
            {changedOrigin&&<div className="ia-warn" role="alert">
              来源档案已变化，请核对最新意见和原草稿。
              <button type="button" onClick={()=>patch({origin_token:currentOrigin})}>
                {currentOrigin?'已核对最新意见':'不再沿用原意见'}</button>
            </div>}
            <Entry {...{biz,task,step,base,requestJSON,draft,patch,locked}}/>
            <FindingEditor coord={task.coordination} {...{draft,patch}}/>
            <label>{supplement?'补充说明'+(needsNote?'':'（选填）'):correction?'补证说明':step.output||'处理结果'}
              <textarea rows={form?.length||supplement?2:4} maxLength={5000} aria-label={supplement?'补充说明':'本步处理结果'}
                value={draft.note} onChange={e=>patch({note:e.target.value})} placeholder={deciding?'填写处置依据或需要复查的事项':supplement?'填写相关资料或补充说明':'填写核查结果和判断依据'}/></label>
            <div className="ia-file-row"><Photos ids={draft.attachment_ids} {...{base,requestFile,locked}}
              onRemove={id=>patch({attachment_ids:draft.attachment_ids.filter(x=>x!==id)})}/>
            <label className="ia-upload">添加照片{step.photo_required?'（必填）':''} · {draft.attachment_ids.length}/4
              <input type="file" accept="image/jpeg,image/png" aria-label="添加现场照片"
                disabled={locked||!!local.photo||draft.attachment_ids.length>=4} onChange={e=>{const file=e.target.files[0];e.target.value='';upload(file);}}/></label></div>
            {step.condition&&<label>{step.condition}<select aria-label="判断分支条件" value={draft.condition_met==null?'':String(draft.condition_met)}
              onChange={e=>patch({condition_met:e.target.value===''?null:e.target.value==='true'})}>
              <option value="">请选择</option><option value="true">满足</option><option value="false">不满足</option>
            </select></label>}
            {parallel&&<label className="ia-inline ia-option">
              <input type="checkbox" checked={continuing} onChange={e=>setContinue(e.target.checked)}/>
              先派人员核查{field?' · '+owner(app,field):''}
            </label>}
            {parallel&&aircraftPending&&!continuing&&<small>设备任务待核对，可先派人员核查。</small>}
            {reviewing&&<div className="ia-route">复查结果交回值班负责人</div>}
            {!deciding&&!reviewing&&!supplement&&!unanswered&&!continuing&&(wrongBranch?<div role="alert">补证后应交回{correction.role}审核，请核对分支条件。</div>:
              <div className="ia-route">{dest?'下一步 · '+dest.name+'　交给 '+owner(app,dest):'提交后归档'}</div>)}
            <div className="ia-actions">
              <small>{dirty?'草稿未保存':task.note||task.attachment_ids.length||Object.keys(task.answers||{}).length?'草稿已保存':''}</small>
              <button disabled={!dirty||locked||!!local.photo||incident.moved} onClick={()=>act('save')}>保存草稿</button>
              {sendBack&&<button disabled={locked||!!local.photo} className="ia-return-button" onClick={()=>setReturning(true)}>退回补证</button>}
              {deciding&&(incident.stale||incident.error)?
                <button type="button" disabled={locked||incident.busy} onClick={incident.reload}>
                  {incident.moved?'读取最新进度':'刷新核查依据'}</button>:
                deciding?fire.choices.map((choice,i)=>
                <button key={choice} disabled={locked||!!local.photo||changedOrigin||incident.block||
                  (step.photo_required&&!draft.attachment_ids.length)||!draft.note.trim()}
                  className={i===0?'ia-primary':''}
                  onClick={()=>act('advance',{...draft,fire_action:choice})}>{fireLabels[choice]}</button>):
              <button disabled={locked||!!local.photo||changedOrigin||!!wrongBranch||(step.photo_required&&!draft.attachment_ids.length)||(needsNote&&!draft.note.trim())||unanswered||(aircraftPending&&!continuing)||incident.block||!readyToSubmit(task.coordination,draft)} className="ia-primary"
                onClick={()=>act('advance')}>{reviewing?'提交复查结果':continuing?'确认派人核查':supplement?'提交补充资料':correction?'交回审核':dest||unanswered?'提交并交接':'提交并归档'}</button>}
            </div>
            </>}
          </fieldset>}
        </>}
      </section>
      <div>
        {finished&&<>{cameras}<IncidentEvidence {...{incident,locked,base,requestFile,Photo}}/></>}
        <Coordination task={{...task,coordination:deciding||incident.stale||incident.error?{...incident.coordination,advice:null}:incident.coordination}} {...{locked,dirty,patch,draft,base,requestJSON,hold}}
        run={(action,routeToken)=>send({version:task.version,step_id:step.id,action,...(routeToken?{route_token:routeToken}:{})},key,null,true)}/>
        {app.execution==='agents'&&['patrol','harvest'].includes(biz.sheet?.code)&&
          <IndustryPermits {...{task,base,requestJSON,locked,open}} basis={draft.answers?.basis}
            revision={draft.comparison_revision}
            apply={(answers,revision)=>patch({answers:{...draft.answers,...answers},comparison_revision:revision})}/>}
        {app.execution==='agents'&&app.businesses.some(b=>b.sheet?.code==='equipment')&&
          ['planting','harvest','fruit','equipment','smoke','response'].includes(biz.sheet?.code)&&
          <IndustryDispatch {...{task,base,requestJSON,locked,open}}/>}
        <ObjectPanel {...{task,biz,scope,base,requestJSON,locked,open,refresh}}/>
        <Related {...{app,biz,task,locked,open,create}}/>
        <IncidentTrail alert={incident.alert}/>
        <Timeline {...{task,biz,base,requestFile}}/>
        {!!quotes.length&&<details className="ia-card ia-sources"><summary>查看流程依据</summary>
          <small>{app.source?.name}</small>{quotes.map(q=><p key={q}>{q}</p>)}</details>}
      </div>
    </div>
  </>;
}

export default function IndustryDesk({appId,account,requestJSON,requestFile,onRegisterGuard,onBack,onApps,onLogout,onResources}){
  const scope=['ia',account.workspace_id,account.user_id,appId].join(':');
  const path='/industry-apps/'+appId, pendingKey=scope+':request';
  const [app,setApp]=useState(null),[task,setTask]=useState(null),[creating,setCreating]=useState(false);
  const [list,setList]=useState(null),[filter,setFilter]=useState({businessKey:'',offset:0,bucket:'all'});
  const [busy,setBusy]=useState(false),[dirty,setDirty]=useState(false),[upload,setUpload]=useState(false);
  const [error,setError]=useState(''),[notice,message]=useState('');
  const [pending,setPending]=useState(()=>readLocal(pendingKey));
  const [more,expandMenu]=useState(false);
  const [panel,setPanel]=useState('');
  const [alertRevision,bumpAlerts]=useState(0);
  const [dispatchRevision,bumpDispatch]=useState(0);
  const [reopen,setReopen]=useState('');
  const [askLeave,setAskLeave]=useState(null);
  const [recheck,refreshEvidence]=useState(0);
  const deny=useCallback(()=>{
    ++seq.current;setPanel('');
    setBusy(false);setApp(null);setTask(null);setList(null);setError('当前账号无法读取业务，请重新登录或核对权限。');
  },[]);
  useEffect(()=>{
    const title=document.title;
    document.title=app?.name||'业务工作台';
    return ()=>{document.title=title;};
  },[app?.name]);
  const seq=useRef(0),mounted=useRef(true),writing=useRef(false),heading=useRef(null);
  const locked=busy||upload||!!pending&&(!pending.aircraft||!!app);
  const [flightRead,renewFlight]=useState(0);
  const releaseGuard=useSafeLeave(onRegisterGuard,dirty||locked,
    ()=>setError('请先保存草稿或核对正在处理的请求，再离开此页。'));
  const priorAlarm=window.history.state?.areaReturn;
  function url(id='',fromAlarm){
    const q=new URLSearchParams({view:'industry',workspace:account.workspace_id,instance:appId});
    if(id)q.set('task',id);
    const route=fromAlarm?{scope,from:fromAlarm,to:id}:window.history.state?.areaReturn;
    history.replaceState(route?.scope===scope&&route.to===id?{areaReturn:route}:null,'','?'+q);
  }
  const focus=()=>{heading.current?.focus({preventScroll:true});heading.current?.scrollIntoView?.({block:'start'});};
  function showTask(t,fromAlarm){
    setTask(t);setDirty(false);setCreating(false);setAskLeave(null);setReopen('');url(t.id,fromAlarm);focus();
  }
  function dispatchChanged(id,joined){
    // A failed refresh must not leave an obsolete accept/dispatch button usable.
    setTask(null);setList(null);url(id);setReopen(id);bumpDispatch(v=>v+1);
    read(id,filter,false,joined?'已合并处置':'已恢复独立处置');
  }
  async function read(id='',query=filter,boot=false,afterDispatch='',fromAlarm){
    const turn=++seq.current;
    const current=()=>mounted.current&&turn===seq.current;
    setBusy(true);setError('');message('');
    try{
      if(boot||!app||app.release_id){
        const item=await requestJSON(path,{cache:'no-store'});
        if(!current())return;
        if(item.id!==appId||!Array.isArray(item.businesses)||!item.businesses.length)throw Error('应用尚未就绪，请重新进入。');
        setApp(permittedApp(item,account));
      }
      if(id){
        if(!uuid.test(id))throw Error('请返回清单重新选择任务。');
        const row=await requestJSON(path+'/tasks/'+id,{cache:'no-store'});
        if(!current())return;
        if(row.id!==id)throw Error('任务信息已变化，请重新读取。');
        showTask(row,fromAlarm);
        if(afterDispatch){
          message(afterDispatch);
          requestJSON(pagePath(path,query),{cache:'no-store'}).then(page=>{
            if(current()&&Array.isArray(page?.items))setList(page);
          }).catch(()=>{}); // The list is read again when the user returns.
        }
      }else{
        const page=await requestJSON(pagePath(path,query),{cache:'no-store'});
        if(!current())return;
        setFilter(query);setList(page);setTask(null);setCreating(false);setDirty(false);setAskLeave(null);setReopen('');url();focus();
      }
    }catch(e){
      if(!current())return;
      if([401,403,404].includes(e.status)){setApp(null);setTask(null);setList(null);}
      setError(e.message);
    }finally{if(current())setBusy(false);}
  }
  useEffect(()=>{
    mounted.current=true;
    read(new URLSearchParams(location.search).get('task')||'',filter,true);
    return ()=>{mounted.current=false;++seq.current;};
  },[]);
  // Refresh only read-only work. Never replace an editable draft, an upload
  // or a write in progress with a late polling response.
  useEffect(()=>{
    if(app?.execution!=='agents'||locked||creating||dirty||askLeave||(!task&&!list))return;
    if(task&&!['queued','running','paused'].includes(task.automation?.state))return;
    const control=new AbortController(), turn=seq.current;
    const current=()=>!control.signal.aborted&&mounted.current&&turn===seq.current&&!writing.current;
    let timer;
    const delay=task&&task.automation.state!=='paused'?2500:12000;
    async function update(){
      try{
        if(document.visibilityState==='hidden')return;
        const result=await requestJSON(task?path+'/tasks/'+task.id:pagePath(path,filter),
          {signal:control.signal,cache:'no-store'});
        if(!current())return;
        setError(old=>old===progressError?'':old);
        if(task){
          if(result.id!==task.id||result.version<task.version)return;
          if(result.version!==task.version||JSON.stringify(result.automation)!==JSON.stringify(task.automation)){
            setTask(result);message('');
          }
        }else if(Array.isArray(result?.items))setList(result);
      }catch(e){
        if(!current())return;
        if([401,403,404].includes(e.status)){setApp(null);setTask(null);setList(null);}
        setError(progressError);
      }finally{if(current())timer=window.setTimeout(update,delay);}
    }
    timer=window.setTimeout(update,delay);
    return ()=>{control.abort();window.clearTimeout(timer);};
  },[app,task,list,locked,creating,dirty,askLeave,filter,requestJSON,path]);
  function leave(next){
    if(dirty){setAskLeave(()=>next);focus();return;}
    next();
  }
  async function checkAircraft(saved){
    if(writing.current||busy)return;
    const turn=++seq.current;
    const current=()=>mounted.current&&turn===seq.current;
    writing.current=true;
    setBusy(true);setError('');message('');
    try{
      const {taskId,body}=saved;
      if(!uuid.test(taskId)||!uuid.test(body?.request_id)||
          saved.clearKey!==[scope,taskId,body.step_id,body.version].join(':'))throw Error();
      if(!app){
        const item=await requestJSON(path,{cache:'no-store'});
        if(!current())return;
        if(item?.id!==appId||!item.businesses?.length)throw Error();
        setApp(permittedApp(item,account));
      }
      const target=path+'/tasks/'+taskId;
      const result=await requestJSON(target+'/aircraft/check-request',{method:'POST',body:JSON.stringify(body)});
      if(!current())return;
      if(typeof result?.recorded!=='boolean'||!Number.isInteger(result.version)||result.version<1)throw Error();
      const row=await requestJSON(target,{cache:'no-store'});
      if(!current())return;
      const floor=Math.max(body.version,result.version,task?.id===taskId?task.version:1);
      if(row?.id!==taskId||!Number.isInteger(row.version)||row.version<floor)throw Error();
      persist(pendingKey,null);
      setPending(null);renewFlight(n=>n+1);showTask(row);
      message(result.recorded?'设备请求已登记，请按回执办理。':'设备请求未登记，已终止。可继续派人核查。');
    }catch(e){
      if(!current())return;
      if([401,403,404].includes(e.status)){deny();return;}
      setError('暂时无法核对设备请求，请重试。');
    }finally{
      writing.current=false;
      if(current())setBusy(false);
    }
  }
  async function write(body,clearKey,retry,aircraft=false){
    if(retry?.aircraft)return checkAircraft(retry);
    if(writing.current||(!retry&&pending))return;
    writing.current=true;
    const saved=retry||{...(aircraft?{aircraft:true}:{}),taskId:body.action?task.id:null,body:{...body,request_id:crypto.randomUUID()},clearKey};
    setError('');message('');setBusy(true);setAskLeave(null);++seq.current;
    let sent=false,accepted=false;
    try{
      if((saved.taskId&&!uuid.test(saved.taskId))||!saved.clearKey?.startsWith(scope+':'))throw Error('暂存记录不匹配。');
      persist(pendingKey,saved);setPending(saved);
      const route=path+'/tasks'+(saved.taskId?'/'+saved.taskId:'')+(saved.aircraft?'/aircraft':saved.flight?'/flight':'');
      sent=true;
      const result=await requestJSON(route,{method:'POST',body:JSON.stringify(saved.body)});
      accepted=true;
      if(!mounted.current)return;
      if(saved.aircraft||saved.flight){
        if(!Number.isInteger(result?.version))throw Error('请核对飞行任务状态。');
        result.id=saved.taskId;
      }
      if(!result.id||saved.taskId&&result.id!==saved.taskId)throw Error('返回的任务不匹配，请重新核对。');
      const confirmed=await requestJSON(path+'/tasks/'+result.id,{cache:'no-store'});
      if(!mounted.current)return;
      if(confirmed.id!==result.id||confirmed.version<result.version)throw Error('还未读到刚保存的结果，请重新核对。');
      if(saved.taskId)discardDraft(saved.clearKey);
      persist(saved.clearKey,null);persist(pendingKey,null);setPending(null);showTask(confirmed);
      message(result.report_added?'上报内容已补入当前事件。':confirmed.status==='completed'?'已归档':confirmed.version>result.version?'已读取最新进度':
        saved.body.fire_action==='respond'?'已转应急处置，原警情继续跟进。':
        saved.aircraft||saved.flight?'已提交，请查看飞行任务进度':saved.body.action==='save'?'草稿已保存':saved.body.action==='accept'?'已签收':
        saved.body.action==='return'&&correctionOf(confirmed)?'已退回给 '+owner(confirmed.task_app||app,getStep(confirmed.task_app||app,confirmed))+' 补证。':
        confirmed.automation?'已提交':'已交给 '+owner(confirmed.task_app||app,getStep(confirmed.task_app||app,confirmed))+'，等待签收。');
    }catch(e){
      if(!mounted.current)return;
      if(!sent||(!accepted&&[400,403,404,409,413,422].includes(e.status))){
        setPending(null);try{persist(pendingKey,null);}catch{}
      }
      if(e.status===401||e.status===403){setApp(null);setList(null);setTask(null);}
      if(e.status===409&&saved.body.evidence_token)refreshEvidence(n=>n+1);
      if(!saved.taskId&&!accepted&&e.status===409&&saved.body.release_id){
        const fresh=await requestJSON(path,{cache:'no-store'}).catch(()=>null);
        if(mounted.current&&fresh?.id===appId&&fresh.release_id!==saved.body.release_id){
          setApp(permittedApp(fresh,account));setError('应用已更新到第 '+fresh.release_number+' 版，请核对业务和填写内容后再提交。');return;
        }
      }
      setError(accepted?'已收到提交回执，暂时无法核对最新记录。':e.message||'暂时未能保存，请重试。');
    }finally{writing.current=false;if(mounted.current)setBusy(false);}
  }
  function start(biz,parent){
    leave(()=>{setCreating({businessKey:biz.key,parent});setError('');message('');focus();});
  }
  return <main className={task?'ia-desk ia-detail':'ia-desk'}>
    <div className="ia-bar ia-title">
      <h1 ref={heading} tabIndex={-1}>{app?.name||'业务工作台'}{!task&&app?.has_history&&<small> · 第 {app.release_number} 版</small>}</h1>
    {(busy||upload||notice)&&<p className="ia-notice" role="status">{upload?'正在保存照片…':busy?'正在处理…':notice}</p>}
      <div className="ia-actions">
        {app?.execution==='agents'&&app.businesses.some(b=>b.sheet?.code==='smoke'&&app.coordination?.[b.key])&&
          <IncidentBell key={scope} {...{path,requestJSON,locked,deny}} quiet={!!(task||creating)} currentId={task?.id}
            version={dispatchRevision+':'+(task?.version||0)} onArrival={bumpAlerts} open={id=>leave(()=>read(id))}/>}
        {app?.execution==='agents'&&!creating&&<>
          {app.businesses.some(b=>b.sheet?.code==='risk')&&
            <button disabled={locked} onClick={()=>setPanel('risk')}>火险巡护</button>}
          <button disabled={locked} onClick={()=>setPanel('map')}>态势地图</button>
          <button disabled={locked} onClick={()=>setPanel('chat')}>业务助手</button>
        </>}
        <button className="fx-more" aria-expanded={more} onClick={()=>expandMenu(!more)}>{more?'收起':'更多'}</button>
        <div className={'fx-extra'+(more?' fx-shown':'')}>
        {app?.execution==='agents'&&!creating&&
          <button disabled={locked} onClick={()=>setPanel('improve')}>改进建议</button>}
        {app&&!creating&&<References {...{app,account,requestJSON,requestFile,locked}}/>}
        {!creating&&<button disabled={locked} onClick={()=>leave(()=>read(task?.id))}>刷新</button>}
        <button disabled={locked} onClick={()=>leave(onApps)}>切换应用</button>
        <button disabled={locked} onClick={()=>leave(onBack)}>返回配置</button>
        {onLogout&&<details className="ia-account"><summary>{safePerson(account.display_name)||roleName(account.role)}</summary>
          <button disabled={locked} onClick={()=>leave(onLogout)}>退出登录</button>
        </details>}
        </div>
        {app&&!task&&!creating&&<button className="ia-primary" disabled={locked} onClick={()=>{setCreating(true);message('');setError('');}}>发起任务</button>}
      </div>
    </div>
    {error&&<div role="alert">{error} {!pending&&!task&&!creating&&<button disabled={busy} onClick={()=>read(reopen)}>{reopen?'重新读取任务':'重新读取清单'}</button>}</div>}
    {pending&&!busy&&<div className="ia-warn">{pending.aircraft?'设备请求状态待确认。':'上次提交还需核对，原内容已保留。'}
      <button onClick={()=>write(null,null,pending)}>{pending.aircraft?'核对设备请求':'核对并重试原请求'}</button></div>}
    {askLeave&&<div className="ia-warn">{creating?'暂存失败，离开将丢失未保存的内容。':'还有未保存的内容，请先保存草稿。'}
      <button disabled={locked} onClick={()=>setAskLeave(null)}>继续填写</button>
      <button disabled={locked} onClick={()=>{const go=askLeave;releaseGuard();setDirty(false);setAskLeave(null);go();}}>{creating?'放弃更改并离开':'暂存在本页并离开'}</button></div>}

    {app&&panel&&(panel==='risk'?
      <IndustryRisk {...{app,path,requestJSON}} onClose={()=>setPanel('')} open={id=>{setPanel('');leave(()=>read(id));}}/>:
      panel==='improve'?
      <IndustryImprovement {...{path,requestJSON}} onClose={()=>setPanel('')} open={id=>leave(()=>read(id))}/>:
      <IndustryScene {...{task,path,requestJSON,requestFile,alertRevision}} mode={panel} onClose={()=>setPanel('')}
        open={id=>{if(task?.id!==id)leave(()=>read(id));}}/>)}
    {!creating&&task&&priorAlarm?.scope===scope&&priorAlarm.to===task.id&&uuid.test(priorAlarm.from)&&priorAlarm.from!==task.id&&
      <button type="button" className="ia-area-return" aria-label="返回本次报警" disabled={locked} onClick={()=>leave(()=>read(priorAlarm.from))}>返回本次报警</button>}
    {app&&(creating?<StartTask {...{app,scope,locked,path,requestJSON,setDirty}} businessKey={creating.businessKey||filter.businessKey} parent={creating.parent} submit={write} onCancel={()=>leave(()=>setCreating(false))}/>:
      task?<CaseDetail key={task.id+':'+task.version+':'+flightRead} app={task.task_app||app} {...{task,scope,requestFile,requestJSON,locked,setDirty,setError,deny,recheck}}
        refresh={()=>read(task.id)} dispatchChanged={dispatchChanged} create={start}
        open={(id,fromAlarm)=>leave(()=>read(id,filter,false,'',fromAlarm===true?task.id:undefined))}
        changed={()=>{message('');setError('');}} base={path+'/tasks/'+task.id} send={write} uploading={setUpload} back={()=>leave(()=>read())}/>:
      list&&<>
        {requestFile&&account.role==='admin'&&app.execution==='agents'&&app.businesses.some(b=>b.sheet?.code==='smoke')&&
          <SmokeReview key={'smoke:'+scope} base={path} {...{Photo,requestJSON,requestFile,locked}}
            setBusy={setUpload} openTask={id=>leave(()=>read(id))}/>}
        {account.role==='admin'&&app.execution==='agents'&&app.businesses.some(b=>b.sheet?.code==='smoke')&&
          <HeatReview key={scope} base={path} {...{requestJSON,locked}}/>}
        <Directory {...{app,locked,start}} businessKey={filter.businessKey} select={businessKey=>read('',{...filter,offset:0,businessKey})}>
        {app.execution==='agents'&&app.businesses.some(b=>b.sheet?.code==='equipment')&&
          <DispatchInbox base={path} {...{requestJSON,locked}} open={id=>leave(()=>read(id))}/>}
        <CaseList {...{app,account,...filter,...list}} loading={locked}
        management={account.role==='admin'&&app.execution==='agents'&&
          <AgentManagement Photo={Photo} requestFile={requestFile} smoke={app.businesses.some(b=>b.sheet?.code==='smoke')} base={path} {...{requestJSON,locked}} onSaved={()=>read()}
            onApps={()=>leave(onApps)} onResources={onResources&&(()=>leave(onResources))} open={id=>read(id)}/>}
        change={next=>read('',{...filter,offset:0,...next})} open={id=>read(id)}/></Directory></>)}
  </main>;
}
