import React,{useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {ComparisonMode,JumpReference,Photo,Timeline,bounded,usePhoto,viewport} from './IndustryFireOnset';
import {delayLabel,micros} from './fire-onset-delay.mjs';
import './industry-before-alarm.css';

function validSequence(current){
  const data=current.before_alarm;
  if(!data||current.triggered!==true||current.supplement||current.historical||current.delayed
    ||current.review_only||current.picture_issue||!Array.isArray(data.frames)
    ||!data.frames.length||data.frames.length>8)return false;
  const alarm=micros(data.alarm_at),observed=micros(current.observed_at);
  if(alarm===null||observed===null)return false;
  // The task may serialize fewer fractional digits than the original camera.
  const digits=t=>t.match(/\.(\d+)/)?.[1].length||0;
  const unit=10**(6-Math.min(digits(data.alarm_at),digits(current.observed_at)));
  if(Math.floor(alarm/unit)!==Math.floor(observed/unit))return false;
  let previous=null;
  return data.frames.every((frame,index)=>{
    const at=micros(frame?.at);
    if(frame?.index!==index||at===null||at>=alarm||alarm-at>60000000
      ||(previous!==null&&previous>=at))return false;
    previous=at;
    return true;
  });
}

const impressions={smoke:'疑似烟雾',cloud:'疑似云雾',landmark:'固定地物',uncertain:'看不清'};

function useImpressions(url,requestJSON,frames,onDenied,onSaveState){
  const [notes,setNotes]=useState(null);
  const [busy,setBusy]=useState(false);
  const [error,warn]=useState('');
  const [retry,remember]=useState(null);
  const [message,tell]=useState('');
  const request=useRef(null);
  async function submit(body=null){
    if(request.current||!requestJSON)return;
    const ctrl=new AbortController();
    request.current=ctrl;
    onSaveState(body?'saving':null);
    setBusy(true);warn('');tell('');
    try{
      const value=await bounded(ctrl,signal=>requestJSON(url+'/before-notes',{
        signal,cache:'no-store',...(body?{method:'POST',body:JSON.stringify(body)}:{})}));
      if(ctrl.signal.aborted)return;
      if(!Number.isSafeInteger(value?.version)||value.version<0||!Array.isArray(value.frames)
        ||value.frames.length!==frames.length||!value.frames.every((v,i)=>v.index===i&&v.at===frames[i].at
          &&(v.note===null?v.by===null:Object.hasOwn(impressions,v.note)&&['me','other'].includes(v.by))))
        throw Error();
      setNotes(value);remember(null);onSaveState(null);
      if(body){
        const changed=value.version!==body.version+1||value.frames[body.index].note!==body.note;
        tell(changed?'初判已更新，请核对':body.note?'已保存初判':'已撤销初判');
      }
    }catch(e){
      if(ctrl.signal.aborted)return;
      if([401,403,404].includes(e?.status)){onSaveState(null);onDenied(true);return;}
      if([409,422].includes(e?.status)){
        remember(null);setNotes(null);onSaveState(null);
        warn('记录有变化，请重新核对');
      }else{
        remember(body);
        onSaveState(body?'unconfirmed':null);
        warn(body?'保存结果待确认':'初判未能加载');
      }
    }finally{
      if(request.current===ctrl){request.current=null;setBusy(false);}
    }
  }
  useEffect(()=>{
    submit();
    return ()=>{request.current?.abort();request.current=null;};
  },[url]);
  return {notes,busy,error,retry,message,submit,tell};
}

function Compare({url,requestFile,requestJSON,regions,data,onDenied,onSaveState}){
  const {alarm_at:alarm,frames}=data;
  const [index,pick]=useState(frames.length-1);
  const [comparison,compare]=useState('pair');
  const {notes,busy,error,retry,message,submit,tell}=useImpressions(url,requestJSON,frames,onDenied,onSaveState);
  const [focus,choose]=useState(null);
  const [view,move]=useState(()=>viewport(1));
  const selected=frames[index];
  const before=usePhoto(url+'/before/'+selected.index,requestFile);
  const original=usePhoto(url,requestFile);
  const denied=before.denied||original.denied;
  useEffect(()=>{if(denied){onSaveState(null);onDenied(true);}},[denied,onDenied,onSaveState]);
  if(denied)return null;
  const mismatch=before.ratio&&original.ratio&&Math.abs(before.ratio-original.ratio)>.001;
  const ready=!!(before.ratio&&original.ratio&&!mismatch);
  const mode=ready?comparison:'pair';
  const selectedNote=notes?.frames[index];
  const pending=!!retry||(busy&&!!notes);
  function select(next){
    if(pending)return;
    if(comparison==='alarm')compare('before');
    tell('');pick(next);
  }
  function note(value){
    if(notes&&ready&&!busy&&!error&&mode!=='alarm')
      submit({index,version:notes.version,note:value,request_id:crypto.randomUUID()});
  }
  const difference=frame=>delayLabel((micros(alarm)-micros(frame.at))/1000000);
  function locate(i){
    const [l,t,r,b]=regions[i].box;
    const scale=[8,4,2].find(k=>Math.max(r-l,b-t)*k<=.8)||1;
    choose(i);
    move(viewport(scale,(l+r)/2,(t+b)/2));
  }
  function zoom(k){
    if(k===1)choose(null);
    move(viewport(k,view.x,view.y));
  }
  const shared={view:mismatch?viewport(1):view,move,ready,alarm,
    region:!mismatch&&regions[focus]?.box,other:regions[focus]?.kind==='secondary'};
  return <>
    <div className="ifo-tools">
      <b aria-live="polite">相差 {difference(selected)}</b>
      <ComparisonMode mode={mode} change={compare} disabled={!ready}/>
      {regions.length>0&&<div className="ibf-places" role="group" aria-label="定位报警处">
        {regions.map((r,i)=><button type="button" key={i} disabled={!ready}
          aria-pressed={focus===i} onClick={()=>locate(i)}
          aria-label={r.kind==='primary'&&regions[1]?.kind==='primary'?'报警位置 '+(i+1):undefined}>
          {r.kind==='secondary'?'另一处疑点':regions[1]?.kind==='primary'?<><span>报警</span>位置 {i+1}</>:'定位报警处'}
        </button>)}
      </div>}
      <div role="group" aria-label="同步缩放">
        {[1,2,4,8].map(k=><button type="button" key={k} disabled={!ready}
          aria-pressed={shared.view.k===k} onClick={()=>zoom(k)}>{k===1?'全图':k+'×'}</button>)}
      </div>
      {!!mismatch&&<span role="alert">画面比例不同，仅显示全图</span>}
    </div>
    <div className="ifo-pair" data-mode={mode}>
      <Photo key={index} title="报警前画面" photo={before} at={selected.at} guide="报警位置对照" {...shared}
        jump={<JumpReference {...{frames,selected,select}} disabled={pending}/>}/>
      <Photo title="报警原图" photo={original} at={alarm} guide="报警位置" {...shared}/>
    </div>
    <Timeline {...{frames,selected,select,alarm}} disabled={pending}
      describe={f=>impressions[notes?.frames[f.index]?.note]||'早 '+difference(f)}/>
    {requestJSON&&<footer className="ibf-notes">
      {error?<div className="ifo-retry">
        <span role="alert">{error}</span>
        <button type="button" onClick={()=>submit(retry)}>{retry?'重试保存':'重新加载初判'}</button>
        {retry&&<button type="button" onClick={()=>{remember(null);setNotes(null);submit();}}>查看已存记录</button>}
      </div>:<>
        <div role="group" aria-label="报警前画面初判">
          <b>报警前初判</b>
          {Object.entries(impressions).map(([key,label])=><button type="button" key={key}
            aria-pressed={selectedNote?.note===key} onClick={()=>note(key)}
            disabled={!ready||busy||!notes||mode==='alarm'||selectedNote?.note===key}>{label}</button>)}
          <button type="button" disabled={!ready||busy||!selectedNote?.note||mode==='alarm'}
            onClick={()=>note(null)}>撤销初判</button>
        </div>
        <span role="status">{busy?(notes?'保存中':'读取中'):message||
          (selectedNote?.by==='other'?'同事已初判':selectedNote?.by?'已保存初判':'')}</span>
      </>}
    </footer>}
  </>;
}

function BeforeDialog({close,name,...props}){
  const dialog=useRef(null);
  const [denied,setDenied]=useState(false);
  const [saveState,setSaveState]=useState(null);
  useEffect(()=>{
    const el=dialog.current;
    el.showModal();
    return ()=>{if(el.open)el.close();};
  },[]);
  return createPortal(<dialog className="ifo-dialog ibf-dialog" ref={dialog} aria-label="对比报警前画面"
    onCancel={e=>{e.stopPropagation();if(saveState)e.preventDefault();}}
    onClose={e=>{if(!e.currentTarget.open)close();}}>
    <header>
      <div><h2>对比报警前画面</h2><span>{name&&name+' · '}北京时间</span></div>
      <button type="button" disabled={saveState==='saving'} onClick={()=>dialog.current.close()}>
        {saveState==='unconfirmed'?'稍后核对':'关闭'}
      </button>
    </header>
    {denied?<div role="alert" className="ifo-retry">画面已不可用或无权查看
      <button type="button" onClick={()=>setDenied(false)}>重新加载</button>
    </div>:<Compare {...props} onDenied={setDenied} onSaveState={setSaveState}/>}
  </dialog>,document.body);
}

function Launcher(props){
  const [open,setOpen]=useState(false);
  return <>
    <button type="button" className="ia-compare-toggle" aria-haspopup="dialog"
      onClick={()=>setOpen(true)}>对比报警前画面</button>
    {open&&<BeforeDialog {...props} close={()=>setOpen(false)}/>}
  </>;
}

export default function BeforeAlarm({current,url,regions,requestFile,requestJSON}){
  if(!validSequence(current))return null;
  const data=current.before_alarm;
  return <Launcher key={url+data.alarm_at+data.frames.map(f=>f.at).join()}
    {...{url,requestFile,requestJSON,regions,data}} name={current.camera_name}/>;
}
