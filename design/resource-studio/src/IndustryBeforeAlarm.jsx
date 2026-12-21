import React,{useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {JumpReference,Photo,Timeline,usePhoto,viewport} from './IndustryFireOnset';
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

function Compare({url,requestFile,regions,data,onDenied}){
  const {alarm_at:alarm,frames}=data;
  const [index,select]=useState(frames.length-1);
  const [focus,choose]=useState(null);
  const [view,move]=useState(()=>viewport(1));
  const selected=frames[index];
  const before=usePhoto(url+'/before/'+selected.index,requestFile);
  const original=usePhoto(url,requestFile);
  const denied=before.denied||original.denied;
  useEffect(()=>{if(denied)onDenied(true);},[denied,onDenied]);
  if(denied)return null;
  const mismatch=before.ratio&&original.ratio&&Math.abs(before.ratio-original.ratio)>.001;
  const ready=!!(before.ratio&&original.ratio&&!mismatch);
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
    <div className="ifo-pair">
      <Photo key={index} title="报警前画面" photo={before} at={selected.at} guide="报警位置对照" {...shared}
        jump={<JumpReference {...{frames,selected,select}}/>}/>
      <Photo title="报警原图" photo={original} at={alarm} guide="报警位置" {...shared}/>
    </div>
    <Timeline {...{frames,selected,select,alarm}} describe={f=>'早 '+difference(f)}/>
  </>;
}

function BeforeDialog({close,name,...props}){
  const dialog=useRef(null);
  const [denied,setDenied]=useState(false);
  useEffect(()=>{
    const el=dialog.current;
    el.showModal();
    return ()=>{if(el.open)el.close();};
  },[]);
  return createPortal(<dialog className="ifo-dialog ibf-dialog" ref={dialog} aria-label="对比报警前画面"
    onCancel={e=>e.stopPropagation()} onClose={e=>{if(!e.currentTarget.open)close();}}>
    <header>
      <div><h2>对比报警前画面</h2><span>{name&&name+' · '}北京时间</span></div>
      <button type="button" onClick={()=>dialog.current.close()}>关闭</button>
    </header>
    {denied?<div role="alert" className="ifo-retry">画面已不可用或无权查看
      <button type="button" onClick={()=>setDenied(false)}>重新加载</button>
    </div>:<Compare {...props} onDenied={setDenied}/>}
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

export default function BeforeAlarm({current,url,regions,requestFile}){
  if(!validSequence(current))return null;
  const data=current.before_alarm;
  return <Launcher key={data.alarm_at+data.frames.map(f=>f.at).join()}
    {...{url,requestFile,regions,data}} name={current.camera_name}/>;
}
