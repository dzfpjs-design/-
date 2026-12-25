import React,{useCallback,useEffect,useRef,useState} from 'react';
import './industry-video-review.css';
import {CompareHints} from './IndustrySmokeFocus';
import FireOnset from './IndustryFireOnset';
import HintBoard from './IndustryHintBoard';
import HintContext from './IndustryHintContext';
import HintHistory from './IndustryHintHistory';
import AlarmDaily from './IndustryAlarmDaily';
import {cueViewport,viewport} from './industry-review-viewport.mjs';

const labels={smoke:'有烟',clear:'未见烟',uncertain:'看不清'};
const views={pending:'待复核',reviewed:'已复核'};
const saved={authorize:'已允许本机学习',reassess:'',revoke:'已撤销学习授权',publish:'已启用补查方案',rollback:'已回退',restore_default:'已恢复原补查规则',
  start_sampling:'已开启抽查',stop_sampling:'已停止抽查'};
const pageSize=20;
const stamp=value=>new Date(value).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,
});

function Recheck({result,checkError,check,disabled,base,Photo,requestFile,cooldown,showIssue}){
  const [expanded,expand]=useState(false);
  const state=result?.state||(checkError?'failed':null);
  if(!state)return null;
  const conclusion=result?.alarm?'疑似烟雾，达到告警线':
    ['weak','persistent','broad'].includes(result?.category)?'画面有疑点，未达告警线':'未达告警线';
  const photo=state==='ready'&&result.signal&&Photo;
  return <section aria-label="复查结果" data-state={state}>
    {checkError&&state==='ready'&&<p role="alert">{checkError}</p>}
    {state==='pending'?<small role="status">复查中，等待新画面…</small>:
      state==='failed'?<div className="ia-actions">
        {showIssue&&<span role="alert">{checkError||result.reason||'复查未取得新画面。'}</span>}
        <button type="button" disabled={disabled} onClick={check}>
          {cooldown?cooldown+' 秒后可复查':'重试复查'}</button>
      </div>:state==='ready'&&<div className={expanded?'iv-result':undefined}>
        {expanded&&photo&&<div>
          <Photo url={base+'/frame/'+encodeURIComponent(result.signal)} requestFile={requestFile} label="复查原图"/>
        </div>}
        <div className="ia-actions">
          <small role="status">复查结果 · <time dateTime={result.at}>{stamp(result.at)}</time> · <strong className={result.alarm?'iv-alarm':''}>{conclusion}</strong></small>
          {photo?<button type="button" aria-expanded={expanded} onClick={()=>expand(v=>!v)}>
            {expanded?'收起复查画面':'查看复查画面'}</button>:<small>复查原图暂不可用</small>}
        </div>
      </div>}
  </section>;
}

function RecurringArea({frame}){
  const elapsed=(frame.interval_ms??(Date.parse(frame.at)-Date.parse(frame.earlier)))/1000;
  if(!Array.isArray(frame.area)||frame.area.length!==4||!(elapsed>=2&&elapsed<=6))return null;
  const [l,t,r,b]=frame.area;
  const x=Math.min(2,Math.floor(1.5*(l+r))),y=Math.min(2,Math.floor(1.5*(t+b)));
  const area=['左上方','上方','右上方','左侧','中央','右侧','左下方','下方','右下方'][y*3+x];
  return <p>画面{area} · {Math.round(elapsed)} 秒前同一位置也有疑点</p>;
}

function Candidate({data,blocked,confirm,ask,save}){
  const {candidate,active,suspended,note,previous,comparison}=data;
  const canRollback=active||suspended;
  const learning=data.learning===true;
  const permission=learning?'revoke':'authorize';
  const canPublish=candidate?.recommended&&!candidate.active&&!data.blocked_by_hint&&!data.blocked_by_sample;
  const misplaced=(data.blocked_by_hint&&data.hint_check?.misplaced)||
    (data.blocked_by_sample&&comparison?.misplaced);
  return <section className="ivr-model" aria-label="本机位补查">
    <div className="ia-bar">
    {confirm===permission?<><p>{learning?'撤销后将停用本机位的学习方案，保留复核记录。':
        '允许本机用已归档事件学习，并用抽查结果核对补查效果？'}</p>
        <div className="ia-actions">
          <button type="button" disabled={blocked} onClick={()=>ask('')}>取消</button>
          <button type="button" className="ia-primary" disabled={blocked} onClick={()=>save({action:permission})}>
            {learning?'确认撤销':'确认允许'}</button>
        </div></>:<>
        <small>{learning?'本机学习已开启':'仅保存复核记录'}</small>
        <button type="button" disabled={blocked||!!confirm} onClick={()=>ask(permission)}>
          {learning?'撤销学习授权':'允许本机学习'}</button>
      </>}
    </div>
    {learning&&data.needs_evaluation&&!confirm&&
      <button type="button" disabled={blocked} onClick={()=>save({action:'reassess'})}>重新评估</button>}
    {learning&&confirm!==permission&&(candidate||canRollback)?<>
    <div className="ia-bar"><b>补查建议</b>
      <span>{suspended?'已暂停':active?'已启用':canPublish?'可启用':'暂不建议启用'}</span>
    </div>
    {candidate&&<details>
      <summary>查看复核效果</summary>
      <table>
        <thead><tr><th>复核事件</th><th>原方案</th><th>补查方案</th></tr></thead>
        <tbody>
          <tr><th>有烟事件获提示</th><td>{candidate.baseline_hits} / {candidate.holdout_positive}</td><td>{candidate.candidate_hits} / {candidate.holdout_positive}</td></tr>
          <tr><th>无烟误判</th><td>{candidate.baseline_false} / {candidate.holdout_negative}</td><td>{candidate.candidate_false} / {candidate.holdout_negative}</td></tr>
        </tbody>
      </table>
      <small>用于学习的事件　有烟 {candidate.train_positive} 起 · 无烟 {candidate.train_negative} 起</small>
      {comparison&&(comparison.clear+comparison.smoke+comparison.skipped)>0&&
        <p>未报警画面　有烟获提示 {comparison.found} / {comparison.smoke} 张 · 误判无烟 {comparison.false} / {comparison.clear} 张
          {comparison.skipped>0&&' · 无法比对 '+comparison.skipped+' 张'}</p>}
    </details>}
    {data.blocked_by_hint||data.blocked_by_sample?<p role="alert">{
      suspended?(data.blocked_by_sample?'抽查资料无法核对，暂用原规则。':'补查记录无法核对，暂用原规则。'):
      data.blocked_by_hint&&data.hint_check?.false?'新方案会重复提示已排除的画面，暂不能启用。':
      data.blocked_by_sample&&comparison?.false?'抽查发现补查方案会误报 '+comparison.false+' 张无烟画面，已暂停启用。':
      misplaced?'补查位置与标记不符，已暂停启用。':
      data.blocked_by_hint?'补查记录无法核对，暂不能启用。':'抽查资料无法核对，暂不能启用。'}</p>:
      note&&<small>{note}</small>}
    {['publish','rollback'].includes(confirm)&&<p>{confirm==='publish'?'将新补查方案用于这个机位？':
      suspended?'资料恢复后仍停用此方案？':previous?'退回上一版补查方案？':'停止使用这个机位的新补查方案？'}</p>}
    <div className="ia-actions">
      {confirm?<><button type="button" disabled={blocked} onClick={()=>ask('')}>取消</button>
        <button type="button" className="ia-primary" disabled={blocked||(confirm==='publish'?!canPublish:!canRollback)}
          onClick={()=>save({action:suspended&&confirm==='rollback'?'restore_default':confirm})}>{confirm==='publish'?'确认启用':suspended?'确认停用':'确认退回'}</button></>:
        <>{canRollback&&<button type="button" disabled={blocked} onClick={()=>ask('rollback')}>{suspended?'停用此方案':previous?'退回上一版':'退回原方案'}</button>}
          {canPublish&&<button type="button" className="ia-primary" disabled={blocked}
            onClick={()=>ask('publish')}>{active?'更新补查方案':'启用补查方案'}</button>}</>}
    </div>
    </>:learning&&!confirm&&note&&<small>{note}</small>}
  </section>;
}

function regionStyle([x1,y1,x2,y2],scale){
  // Leave the border thin even on the smallest plume at 4×.
  return {left:x1*100+'%',top:y1*100+'%',width:(x2-x1)*100*scale+'%',height:(y2-y1)*100*scale+'%',
    transformOrigin:'top left',transform:'scale('+1/scale+')'};
}

function useDetail(highUrl,requestFile,withdraw,image,lossless){
  const [high,display]=useState(''),[pending,wait]=useState(false),[failed,fail]=useState(false);
  const current=useRef(null);
  function release(){
    const task=current.current;
    if(!task)return;
    current.current=null;
    clearTimeout(task.timer);task.ctrl.abort();
    if(task.url)URL.revokeObjectURL(task.url);
  }
  useEffect(()=>release,[highUrl]);
  function original(error=false){
    release();display('');wait(false);fail(error);
  }
  async function showHigh(){
    if(!highUrl||current.current)return;
    const task={ctrl:new AbortController()};
    current.current=task;
    task.timer=setTimeout(()=>{if(current.current===task)original(true);},12000);
    wait(true);fail(false);
    try{
      const res=await requestFile(highUrl,{signal:task.ctrl.signal,cache:'no-store'});
      if(!res.ok)throw Object.assign(Error(),{status:res.status});
      const blob=await res.blob();
      if(current.current!==task)return;
      if(blob.type.split(';')[0]!== (lossless?'image/png':'image/jpeg'))return original(true);
      // Swap only once decoded, keeping the original view and any hand-drawn box intact.
      const next=new Image();
      next.src=task.url=URL.createObjectURL(blob);
      await next.decode();
      if(current.current!==task)return;
      if(next.naturalWidth!==image.current.naturalWidth||next.naturalHeight!==image.current.naturalHeight)
        return original(true);
      clearTimeout(task.timer);display(task.url);wait(false);
    }catch(error){
      if(current.current!==task)return;
      original(true);
      if([401,403,404,409].includes(error?.status))withdraw();
    }
  }
  return {high,pending,failed,original,showHigh};
}

function RegionPreview({src,label,close,region,votes,locked,choose,cue,highUrl,requestFile,withdraw,lossless}){
  const image=useRef(null),detail=useDetail(highUrl,requestFile,withdraw,image,lossless);
  const detailLabel=lossless?'无损截图':'高清';
  const [loaded,load]=useState(false),[failed,fail]=useState(false);
  const [editing,edit]=useState(false),[draft,draw]=useState(null),[dragging,drag]=useState(false);
  const [view,show]=useState(()=>viewport(1,0,0)),[moving,pan]=useState(false);
  const [inspecting,inspect]=useState(false);
  const start=useRef(null);
  const visible=editing?draft:region;
  const target=cue&&cueViewport(cue);
  const drawing=editing&&!moving, movable=view.scale>1&&!drawing;
  function toggleCue(){
    if(inspecting){zoom(1);return;}
    show(target);
    inspect(true);
  }
  function zoom(scale){
    if(scale===1)inspect(false);
    const box=draft||region;
    const focus=view.scale===1&&box;
    const cx=focus?(box[0]+box[2])/2:(.5-view.x)/view.scale;
    const cy=focus?(box[1]+box[3])/2:(.5-view.y)/view.scale;
    show(viewport(scale,.5-cx*scale,.5-cy*scale));pan(false);
  }
  function point(event){
    const {left,top,width,height}=event.currentTarget.getBoundingClientRect();
    // The canvas includes offscreen pixels. Stop the selection at the visible edge.
    const unit=(n,offset)=>Number(Math.min((1-offset)/view.scale,Math.max(-offset/view.scale,n)).toFixed(6));
    return [unit((event.clientX-left)/width,view.x),unit((event.clientY-top)/height,view.y)];
  }
  function begin(e){
    if((!drawing&&!movable)||locked||e.button!==0||e.isPrimary===false||start.current)return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag(true);
    if(movable){
      const {width,height}=e.currentTarget.getBoundingClientRect();
      start.current={id:e.pointerId,view,x:e.clientX,y:e.clientY,w:width/view.scale,h:height/view.scale};
      return;
    }
    const [x,y]=point(e);
    start.current={id:e.pointerId,x,y,previous:draft};
    draw(null);
  }
  function move(e){
    const origin=start.current;
    if(!origin||origin.id!==e.pointerId)return;
    if(origin.view){
      show(viewport(origin.view.scale,origin.view.x+(e.clientX-origin.x)/origin.w,
        origin.view.y+(e.clientY-origin.y)/origin.h));
      return;
    }
    const [x,y]=point(e);
    const box=[Math.min(origin.x,x),Math.min(origin.y,y),Math.max(origin.x,x),Math.max(origin.y,y)];
    const {width,height}=e.currentTarget.getBoundingClientRect();
    if((box[2]-box[0])*width>=2&&(box[3]-box[1])*height>=2)return box;
    return null;
  }
  function finish(e,cancelled){
    if(!start.current||e.pointerId!==start.current.id)return;
    if(start.current.view){
      if(cancelled)show(start.current.view);else move(e);
    }else draw(cancelled?start.current.previous:move(e)??start.current.previous);
    start.current=null;drag(false);
  }
  function reset(active){
    start.current=null;drag(false);draw(null);pan(false);edit(active);inspect(false);
  }
  function shift(e){
    const delta={ArrowLeft:[.2,0],ArrowRight:[-.2,0],ArrowUp:[0,.2],ArrowDown:[0,-.2]}[e.key];
    if(!delta||dragging||view.scale===1)return;
    e.preventDefault();
    show(viewport(view.scale,view.x+delta[0],view.y+delta[1]));
  }
  return <>
    {loaded&&highUrl&&<div className="ivr-quality" role="group" aria-label="画质" aria-busy={detail.pending}>
      <button type="button" disabled={dragging} aria-pressed={!detail.high} onClick={()=>detail.original()}>{lossless?'常规截图':'原图'}</button>
      {detail.failed&&<span role="alert">读取失败</span>}
      <button type="button" disabled={dragging||detail.pending} aria-pressed={!!detail.high}
        aria-label={detail.failed?'重试'+detailLabel:undefined}
        onClick={detail.showHigh}>{detail.pending?'读取中':detail.failed?'重试':detailLabel}</button>
    </div>}
    {loaded&&<div className="ivr-region-head" data-cue={!!cue&&!editing}>
      <div className="ivr-zoom" role="group" aria-label="画面倍率">
        {[1,2,4].map(scale=><button key={scale} type="button" disabled={dragging}
          aria-pressed={view.scale===scale} onClick={()=>zoom(scale)}>{scale===1?'复原':scale+'×'}</button>)}
      </div>
      {cue&&!editing&&<button type="button" className="ivr-locate" disabled={dragging||locked}
        aria-pressed={inspecting} onClick={toggleCue}>{inspecting?'还原画面':target.scale===1?'查看疑点':'放大疑点'}</button>}
      {editing?view.scale>1?
        <button type="button" disabled={dragging} onClick={()=>pan(!moving)}>{moving?'框选烟羽':'平移画面'}</button>:
        <span>{draft&&!dragging?'烟羽位置':'拖动框选烟羽'}</span>:
      <button type="button" disabled={locked} onClick={()=>reset(true)}>{region?'修改位置':'标记烟羽'}</button>}
    </div>}
    <div className="ivr-viewport" role="group" tabIndex={view.scale>1?0:undefined} onKeyDown={shift}
      aria-label={view.scale>1?'放大画面，可用方向键平移':'复核画面'}>
      <div className="ivr-canvas" data-editing={drawing} data-movable={movable}
        style={{transform:'translate('+view.x*100+'%,'+view.y*100+'%) scale('+view.scale+')'}}
        onPointerDown={begin} onPointerMove={e=>{const box=move(e);if(box!==undefined)draw(box);}}
        onPointerUp={e=>finish(e,false)} onPointerCancel={e=>finish(e,true)}
        onLostPointerCapture={e=>finish(e,true)}>
        <img ref={image} src={detail.high||src} alt={label+'大图'} draggable={false} onLoad={({currentTarget:img})=>{
          img.style.setProperty('--ivr-ratio',String(img.naturalWidth/img.naturalHeight));load(true);
        }}
          onError={()=>detail.high?detail.original(true):fail(true)}/>
        {loaded&&cue&&inspecting&&!editing&&<span className="ivr-cue" role="img" aria-label="疑点位置" style={regionStyle(cue,view.scale)}/>}
        {loaded&&visible&&<span className="ivr-region" role="img" aria-label="烟羽位置" style={regionStyle(visible,view.scale)}/>}
      </div>
    </div>
    {failed&&<p role="alert">画面无法打开，请关闭后重试。</p>}
    {loaded&&(editing?<div className="ivr-vote ivr-mark-actions" role="group" aria-label="标记烟羽">
      <button type="button" onClick={()=>reset(false)}>取消</button>
      <button type="button" disabled={!draft||dragging||locked} onClick={()=>reset(true)}>重画</button>
      <button type="button" className="ia-primary" disabled={!draft||dragging||locked}
        onClick={()=>{close();choose('smoke',draft);}}>保存为有烟</button>
    </div>:votes(close))}
  </>;
}

export function Frame({frame,url,requestFile,requestJSON,Photo,locked,submit,tile=false,saved=null,openTask,setBusy,withdraw,focused=false,renderOverlay,onImageState}){
  const [ready,allow]=useState(false);
  const region=frame.label==='smoke'&&frame.region?.length===4?frame.region:null;
  const highUrl=!tile&&frame.detail_id&&(frame.hint||frame.detail)&&!frame.spot?
    url+'/detail/'+encodeURIComponent(frame.detail_id)+'/high':null;
  const cue=(frame.hint||frame.detail)&&!frame.spot&&!frame.label&&frame.review_cue?.length===4?frame.review_cue:null;
  const choose=(label,box=null)=>submit({action:frame.detail?'detail_label':frame.spot?'spot_label':frame.hint?'hint_label':'label',
    frame_id:frame.id,label,...(frame.detail?{detail_version:frame.detail_version}:{}),...(box||region?{region:box}:{})});
  const votes=modal=><div className="ivr-vote" role="group" aria-label="画面判断">
    {Object.entries(labels).map(([label,title])=><button key={label} type="button"
      aria-pressed={label===frame.label} disabled={locked||(!modal&&!ready)||label===frame.label}
      onClick={()=>{
        if(modal)modal();
        choose(label);
      }}>{title}</button>)}
  </div>;
  return <div className="ivr-frame" data-independent={!!(frame.hint||frame.spot||frame.detail)}>
    <div onLoadCapture={e=>{
        if(e.target.matches('img')&&!e.target.closest('.ia-photo > dialog'))allow(true);
      }}
      onErrorCapture={e=>{
        if(e.target.matches('img')&&!e.target.closest('.ia-photo > dialog'))allow(false);
      }}>
      <Photo onUnavailable={highUrl||focused?withdraw:undefined} url={url+(frame.detail?'/detail/':frame.spot?'/spot/':frame.hint?'/hint/':'/')+frame.id} requestFile={requestFile}
        label={frame.detail?'高清复核画面':frame.spot?'未报警画面':frame.hint?'补查画面':'归档画面'}
        markThumbnail {...{renderOverlay,onImageState}} smoke={(frame.hint||frame.detail)&&!tile&&region?[{kind:'primary',box:region}]:undefined}
        renderPreview={props=><RegionPreview key={props.src+':'+highUrl+':'+!!frame.detail_lossless}
          lossless={!!frame.detail_lossless} {...props}
          {...{region,votes,locked,choose,cue,highUrl,requestFile,withdraw}}/>}/>
    </div>
    {tile?(saved||votes(null)):<div className="ivr-verdict">
      <b>{frame.subject}</b>
      {frame.hint&&!frame.label&&frame.wide_hint&&<strong className="ivr-wide">
        {frame.wide_hint.count>1?
          (Math.ceil(frame.wide_hint.interval_ms/100)/10)+' 秒内有 '+frame.wide_hint.count+' 张画面出现大范围疑点':
          '单张画面有大范围疑点'}
      </strong>}
      {cue&&frame.hint&&!frame.detail?<div className="ivh-stamp">
        <time dateTime={frame.at}>{stamp(frame.at)}</time>
        <HintHistory key={[url,frame.id,frame.at,frame.version,cue].join(':')} disabled={locked||!ready}
          {...{frame,url,requestJSON,requestFile,stamp}}/>
      </div>:<time dateTime={frame.at}>{stamp(frame.at)}{region&&<span className="ivr-marked">已标记烟羽</span>}</time>}
      {frame.hint&&!frame.spot&&<HintContext key={frame.id+':'+frame.label}
        locked={locked||!ready} {...{frame,url,requestJSON,openTask,setBusy,stamp}}/>}
      {frame.hint&&frame.earlier&&<RecurringArea frame={frame}/>}
      {frame.hint&&frame.comparison&&<CompareHints {...{frame,url,requestFile,stamp,locked}}/>}
      {frame.field&&<p>现场核查　{frame.field}</p>}
      {(frame.onset||frame.onset_history)&&frame.label==='smoke'&&<FireOnset {...{frame,url,requestFile,requestJSON,locked}}/>}
      {!frame.spot&&!frame.hint&&!frame.detail&&<small>烟雾分值 {Math.round(frame.score*1000)/10}%　{frame.reason}</small>}
      {frame.spot&&frame.label==='smoke'&&<small>{frame.next_alarm?
        '同机位下一条警报 '+stamp(frame.next_alarm):frame.window_closed?'此后 10 分钟内未收到同机位警报':'此后暂未收到同机位警报'}</small>}
      {votes(null)}
    </div>}
  </div>;
}

function Sampling({data,blocked,confirm,ask,submit}){
  const {until,token,full,failed,smoke,clear,unsure}=data.sampling;
  const action=until?'stop_sampling':'start_sampling';
  return <section className="ivr-sampling">
    <div className="ia-bar">
      {confirm===action?<><p>{until?'停止抽查并保留已有记录？':
        '允许本机抽查 30 天？每 6 小时最多保存 1 张未报警原图，期满停止采集，保留复核记录。'}</p>
        <div className="ia-actions">
          <button disabled={blocked} onClick={()=>ask('')}>取消</button>
          <button className="ia-primary" disabled={blocked} onClick={()=>submit({action,consent:token})}>
            {until?'确认停止':'确认开启'}</button>
        </div></>:<>
        <small>{until?'抽查至 '+stamp(until):'未开启定时抽查'}</small>
        <button disabled={blocked||!!confirm} onClick={()=>ask(action)}>{until?'停止抽查':'开启抽查'}</button></>}
    </div>
    {until&&full&&<p>待查画面已满，完成复核后自动继续。</p>}
    {until&&failed&&<p role="alert">本次抽查保存失败，下次自动重试。</p>}
    {data.checked>0&&<small>有烟 {smoke} 张 · 未见烟 {clear} 张 · 看不清 {unsure} 张</small>}
  </section>;
}

function ReviewPanel({initialView,...props}){
  const [daily,showDay]=useState(null);
  const focused=daily?.item;
  if(daily&&!focused)return <AlarmDaily {...props} initial={daily} pageSize={pageSize} labels={labels}
    back={()=>showDay(null)} choose={(query,item)=>showDay({query,item})}/>;
  return <Queue {...props} focused={focused}
    initialView={focused?(focused.label==null?'pending':'reviewed'):initialView}
    openDaily={notice=>showDay({query:daily?.query,returnId:focused?.id,notice})}/>;
}

function Queue({endpoint,requestJSON,requestFile,Photo,busy,setBusy,check,reading,close,initialView,recheck,retryCheck,openTask,focused,openDaily,initialHint}){
  const [view,change]=useState(initialView), [index,position]=useState(focused?.position??initialHint?.position??0);
  const [data,replace]=useState(null), [confirm,ask]=useState(''), [error,warn]=useState('');
  const [notice,say]=useState(''), [retry,retryWith]=useState(null), [loading,wait]=useState(true);
  const serial=useRef(0), writing=useRef(false), backButton=useRef(null);
  const jump=useRef(!focused&&initialView==='hints'?initialHint:null);
  const offset=Math.floor(index/pageSize)*pageSize;
  const count=data?.[view]||0, frame=data?.frames[index-offset];
  const blocked=busy||loading||!!retry||!!error;
  const spot=['spot','checked','missed'].includes(view);
  const hints=['hints','examined','confirmed'].includes(view);
  const detail=['detail','detail_done'].includes(view);
  const [flagged,flag]=useState(false);
  const [recentSmoke,rememberSmoke]=useState(null);
  const [recentHint,rememberHint]=useState(null);
  const [anchor,openBoard]=useState(null);
  async function read(tab,requested,target){
    const generation=++serial.current;
    wait(true);warn('');ask('');retryWith(null);
    if(focused)replace(null);
    try{
      let next=requested;
      for(let attempts=0;attempts<3;attempts++){
        const start=Math.floor(next/pageSize)*pageSize;
        const route=endpoint+'?view='+tab+(start?'&offset='+start:'');
        const reply=await requestJSON(route,{cache:'no-store'});
        if(serial.current!==generation)return;
        if(target){
          const item=reply.frames[requested-start];
          if(tab!=='hints'||item?.id!==target.id||item.label||!item.wide_hint){
            replace(null);warn('待核对画面已变化，请收起后重新选择。');return;
          }
          jump.current=null;
        }
        if(focused){
          // A new archive or a changed label may have moved the row between requests.
          const item=reply.frames[requested-start];
          if(requested!==focused.position||requested>=reply[tab]||item?.id!==focused.id||
            (item.label??null)!==(focused.label??null)){
            warn('画面清单已更新，请返回按日报警核对重新选择。');return;
          }
        }
        next=Math.max(0,Math.min(next,reply[tab]-1));
        if(next<start)continue;
        if(reply[tab]&&!reply.frames[next-start])break;
        replace(reply);change(tab);position(next);return;
      }
      warn('画面清单已更新，请重新读取。');
    }catch{
      if(serial.current===generation){replace(null);warn('暂时无法读取画面。');}
    }finally{
      if(serial.current===generation)wait(false);
    }
  }
  useEffect(()=>{
    backButton.current?.scrollIntoView({block:'nearest'});
    read(initialView,focused?.position??jump.current?.position??0,jump.current);
    return ()=>{serial.current++;};
  },[endpoint]);
  function navigate(tab,next){
    if(blocked)return;
    say('');ask('');flag(false);rememberSmoke(null);rememberHint(null);
    if(tab===view&&next>=offset&&next<offset+data.frames.length)position(next);
    else read(tab,next);
  }
  const withdraw=useCallback(()=>{
    replace(null);rememberHint(null);rememberSmoke(null);retryWith(null);say('');
    warn('记录或权限已变化，请重新读取。');
  },[]);
  async function send(payload){
    if(writing.current)return;
    const generation=++serial.current;
    writing.current=true;setBusy(true);warn('');say('');ask('');rememberSmoke(null);rememberHint(null);
    try{
      const response=await requestJSON(endpoint,{method:'POST',body:JSON.stringify(payload)});
      if(serial.current!==generation)return;
      if(!response?.ok)throw Error();
      if(focused){
        openDaily(response.restored?'已保存，已恢复原补查规则':'已保存 · '+labels[payload.label]);
        return;
      }
      const found=['spot_label','hint_label'].includes(payload.action)&&payload.label==='smoke';
      if(found&&view==='hints'&&frame?.hint&&payload.frame_id===frame.id)
        rememberHint({...frame,label:'smoke',region:payload.region||null});
      if(view==='pending'&&payload.action==='label'&&payload.label==='smoke'
        &&frame?.onset&&payload.frame_id===frame.id)rememberSmoke(frame);
      flag(found);
      say(response.restored?'已保存，已恢复原补查规则':found?'已记录未报警的烟雾画面':payload.label?'已保存 · '+labels[payload.label]:saved[payload.action]);
      await read(view,index);
    }catch(e){
      if(serial.current!==generation)return;
      if([401,403,404,409,422].includes(e?.status)){
        withdraw();
      }else{
        retryWith(payload);warn('保存结果待确认。');
      }
    }finally{
      writing.current=false;setBusy(false);
    }
  }
  const submit=fields=>send({version:data.version,request_id:crypto.randomUUID(),...fields});
  return <>
    <div className="ia-bar">
      <button className="ivr-toggle" type="button" disabled={busy} aria-expanded="true" onClick={close}>收起画面复核</button>
      {focused&&<button type="button" ref={backButton} disabled={busy||!!retry} onClick={()=>openDaily()}>返回按日报警核对</button>}
      {!focused&&data?.sampling&&<div className="ia-actions ivr-section">
        <button disabled={blocked} aria-pressed={!spot&&!hints&&!detail} onClick={()=>navigate('pending',0)}>归档事件</button>
        <button type="button" disabled={blocked||!!confirm} onClick={()=>openDaily()}>按日报警核对</button>
        {(hints||data.hints>0||data.examined>0)&&<button disabled={blocked} aria-pressed={hints}
          onClick={()=>navigate('hints',0)}>补查线索{data.hints?' · '+data.hints:''}</button>}
        {(detail||data.detail>0||data.detail_done>0)&&<button disabled={blocked} aria-pressed={detail}
          onClick={()=>navigate('detail',0)}>高清复核{data.detail?' · '+data.detail:''}</button>}
        <button disabled={blocked} aria-pressed={spot} onClick={()=>navigate('spot',0)}>未报警抽查{data.spot?' · '+data.spot:''}</button>
      </div>}
    </div>
    {spot&&data?.sampling&&<Sampling {...{data,blocked,confirm,ask,submit}}/>}
    {data&&!focused&&<div className="ia-bar">
      <div className="ia-actions">
        {Object.entries(spot?{spot:'待抽查',checked:'已抽查',missed:'有烟'}:
          detail?{detail:'待核对',detail_done:'已核对'}:
          hints?{hints:'待核对',examined:'已核对',confirmed:'有烟'}:views).map(([key,label])=><button key={key} type="button" disabled={blocked}
          aria-pressed={key===view} onClick={()=>navigate(key,0)}>{label} {data[key]}</button>)}
      </div>
      <div className="ia-actions">
        {view==='hints'&&count>1&&frame&&<button type="button" disabled={blocked}
          onClick={()=>openBoard(frame.id)}>多图核对</button>}
        <button type="button" disabled={blocked} onClick={()=>{say('');read(view,index);}}>刷新</button>
      </div>
    </div>}
    {anchor&&<HintBoard {...{anchor,endpoint,requestJSON,requestFile,Photo,Frame,stamp,labels}}
      canCheck={!!check&&!reading&&!busy} close={(smoke,next,now)=>{
        openBoard(null);flag(smoke);say('');read('hints',next);
        if(now&&check)check();
      }}/>}
    {notice&&<small role="status">{notice}</small>}
    {recentHint&&!loading&&!error&&frame?.id!==recentHint.id&&<div className="ivr-recent-hint">
      <Photo url={endpoint+'/hint/'+recentHint.id} requestFile={requestFile} label="刚核对的画面"
        markThumbnail primaryLabel="标记位置" smoke={recentHint.region&&[{kind:'primary',box:recentHint.region}]}/>
      <div><b>{recentHint.subject} · {stamp(recentHint.at)}</b>
        <HintContext key={recentHint.id} frame={recentHint} url={endpoint} locked={blocked}
          {...{requestJSON,openTask,setBusy,stamp}}/>
      </div>
    </div>}
    {recentSmoke&&!error&&<div className="ia-actions">
      <small>{recentSmoke.subject} · {stamp(recentSmoke.at)}</small>
      <FireOnset frame={recentSmoke} url={endpoint} {...{requestFile,requestJSON}} locked={blocked}/>
    </div>}
    {check&&!retryCheck&&(spot||hints)&&(flagged||frame?.label==='smoke')&&<div className="ia-actions">
      <button disabled={blocked||reading||!!confirm} className="ia-primary"
        onClick={async()=>{if(await check())say('');}}>复查当前画面</button>
    </div>}
    {!focused&&recheck}
    {loading&&<small role="status">正在读取画面…</small>}
    {error&&<div role="alert">{error}
      {retry&&<button type="button" disabled={busy} onClick={()=>send(retry)}>重试保存</button>}
      <button type="button" disabled={busy} onClick={()=>read(view,jump.current?.position??index,jump.current)}>重新读取</button></div>}
    {data&&!loading&&frame&&<>
      <Frame key={frame.id} locked={blocked||!!confirm} focused={!!focused} url={endpoint} {...{frame,requestFile,requestJSON,Photo,submit,openTask,setBusy,withdraw}}/>
      {!focused&&count>1&&<div className="ia-bar">
        <button type="button" disabled={blocked||!index} onClick={()=>navigate(view,index-1)}>上一张</button>
        <small>{index+1} / {count}</small>
        <button type="button" disabled={blocked||index+1>=count} onClick={()=>navigate(view,index+1)}>下一张</button>
      </div>}
    </>}
    {data&&!loading&&!frame&&!error&&<p>{{pending:'暂无待复核画面',reviewed:'暂无复核记录',
      detail:'暂无待核对的高清画面',detail_done:'暂无已核对的高清画面',
      hints:'没有待核对的补查线索',examined:'暂无已核对画面',confirmed:'暂无确认有烟的画面',
      spot:data.sampling?.until?'正在等待未报警画面':'暂无待抽查画面',checked:'暂无抽查记录',missed:'暂无确认有烟的画面'}[view]}</p>}
    {!focused&&data&&!loading&&!spot&&!hints&&!detail&&<Candidate {...{data,blocked,confirm,ask}} save={submit}/>}
  </>;
}

export default function IndustryVideoReview({row,url,checkError,cooldown,...rest}){
  const [opened,toggle]=useState(false);
  const base=url+'/'+row.grant_id,endpoint=base+'/review';
  const pending=(row.pending_hints||0)+(row.pending_detail||0);
  const result=row.requested?{state:'pending'}:row.recheck;
  const recheck=<Recheck key={result?.signal||result?.at||result?.state}
    {...{base,result,checkError,cooldown}} showIssue={!!checkError||!row.overdue||!row.issue||row.issue!==result?.reason}
    check={rest.check} disabled={rest.busy||rest.reading}
    Photo={rest.Photo} requestFile={rest.requestFile}/>;
  return <section className="ivr-review" aria-label="画面复核">
    {opened?<ReviewPanel key={endpoint} endpoint={endpoint} initialHint={opened.target}
      initialView={opened.target?'hints':row.pending_detail>0?'detail':row.pending_hints>0?'hints':'pending'} close={()=>toggle(false)} recheck={recheck} {...rest}/>:<>
      {recheck}
      {row.wide_hint&&<button type="button" className={'ivr-toggle'+(row.wide_hint.count>1?' ivr-wide':'')}
        disabled={rest.busy||rest.reading} onClick={()=>toggle({target:row.wide_hint})}>
        {row.wide_hint.count>1?'核对多帧疑点':'核对大范围疑点'} · {stamp(row.wide_hint.at)}
      </button>}
      <button className="ivr-toggle" type="button" disabled={rest.busy} aria-expanded="false"
        onClick={()=>toggle(true)}>画面复核与抽查{pending>0?' · 待核对 '+pending+' 张':''}{row.pending_spot>0?' · 待抽查 '+row.pending_spot+' 张':''}</button></>}
  </section>;
}
