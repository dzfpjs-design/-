import React,{useEffect,useRef,useState} from 'react';

const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
const attemptTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const types={weather:'气象',thermal:'卫星',gap:'卫星',sensor:'烟感'};

function plumeName(region){
  if(!Array.isArray(region)||region.length!==4||!region.every(Number.isFinite))return '其他烟点';
  const [l,t,r,b]=region;
  const side=(a,b)=>Math.max(0,Math.min(2,Math.floor((a+b)*1.5)));
  return [['左上方','上方','右上方'],['左侧','中部','右侧'],['左下方','下方','右下方']][side(t,b)][side(l,r)]+'烟点';
}

export default function HintContext({frame,url,requestJSON,openTask,locked,setBusy,stamp}){
  const [data,show]=useState(null),[attempt,refresh]=useState(0);
  const [confirm,ask]=useState(false),[error,warn]=useState(''),[posting,post]=useState(false);
  const sending=useRef(false),reading=useRef(null);
  const path=url+'/hint/'+frame.id;
  const region=frame.region?.join(',');
  useEffect(()=>{
    const ctrl=new AbortController();
    reading.current=ctrl;
    let expiry,poll,expired=false,generation=0;
    const validity=[];
    const clearValidity=()=>{validity.splice(0).forEach(id=>clearTimeout(id));};
    show(null);warn('');ask(false);
    async function read(initial){
      if(ctrl.signal.aborted||expired)return;
      try{
        const started=performance.now();
        const result=await requestJSON(path+'/context',{signal:ctrl.signal,cache:'no-store'});
        if(ctrl.signal.aborted||expired)return;
        // A sensor may expire long before the photo. Remove stale readings even if
        // a refresh stalls, without disturbing a manual report in progress.
        clearTimeout(expiry);clearValidity();
        const version=++generation;
        const current=()=>version===generation&&!ctrl.signal.aborted&&!expired;
        const elapsed=performance.now()-started;
        const lifetime=result.expires_in*1000-elapsed;
        const remaining=kind=>(result.related_valid_for?.[kind]??Infinity)*1000-elapsed;
        const active=result.active&&lifetime>0;
        const next=active?{...result,related:result.related.filter(row=>remaining(row.kind)>0)}
          :{...result,related:[],satellite_check:null,active:false,confirmation:null};
        show(next);
        ask(open=>open===next.confirmation?open:false);
        if(!active){expired=true;return;}
        for(const {kind} of next.related){
          const ms=remaining(kind);
          if(ms<lifetime){
            validity.push(setTimeout(()=>{
              if(current())show(prev=>prev&&{...prev,related:prev.related.filter(row=>row.kind!==kind)});
            },ms));
          }
        }
        expiry=setTimeout(()=>{
          if(!current())return;
          expired=true;clearTimeout(poll);clearValidity();ask(false);
          show(prev=>prev&&{...prev,related:[],satellite_check:null,active:false,confirmation:null});
        },lifetime);
        const wait=Math.min(result.context_refresh_in??Infinity,result.satellite_check?.refresh_in??Infinity);
        const delay=Math.max(250,wait*1000-elapsed);
        if(wait>0&&delay<lifetime)poll=setTimeout(()=>{if(current())read(false);},delay);
      }catch(e){
        if(ctrl.signal.aborted||expired)return;
        clearValidity();
        if(initial||[401,403,404,409,422].includes(e?.status)){
          ask(false);show(null);warn('暂时无法核对观测');
        }else{
          // A failed background read must not interrupt a manual report.
          show(prev=>prev&&{...prev,related:[],satellite_check:null});
          poll=setTimeout(()=>read(false),10000);
        }
      }
    }
    read(true);
    return ()=>{ctrl.abort();clearTimeout(expiry);clearTimeout(poll);clearValidity();};
  },[path,frame.label,region,requestJSON,attempt]);
  async function send(){
    if(locked||!confirm||confirm!==data?.confirmation||sending.current)return;
    // Ignore every poll started before the write, including delayed responses.
    reading.current?.abort();
    sending.current=true;post(true);setBusy(true);
    try{
      const report=await requestJSON(path+'/report',{
        method:'POST',body:JSON.stringify({confirmation:confirm})
      });
      if(!report?.task_id)throw Error();
      show(null);refresh(i=>i+1);
    }catch(e){
      warn([401,403,404,409,422].includes(e?.status)?'画面或授权已变化':'上报结果待确认');
    }finally{
      ask(false);sending.current=false;post(false);setBusy(false);
    }
  }
  const reload=<button type="button" disabled={locked} onClick={()=>refresh(i=>i+1)}>重新核对</button>;
  if(error)return <div className="ia-actions" role="alert">{error}{reload}</div>;
  if(!data)return <small role="status">正在核对观测…</small>;
  const {report,related,confirmation,active,related_reports:others=[]}=data;
  const smoke=frame.label==='smoke';
  const additional=!!(report&&data.additional&&active&&confirmation);
  const names=others.map(item=>plumeName(item.region));
  const next=data.satellite_check?.next_attempt;
  if(!next&&!related.length&&!smoke&&!report)return null;
  return <section className="ivr-context" aria-label="烟情核对">
    {next&&<small className="ivr-satellite" role="status">下一次尝试接收卫星影像 <time dateTime={next} title={stamp(next)}>{attemptTime.format(new Date(next))}</time></small>}
    {!!related.length&&<div className="ivr-related" aria-live="polite">
      <b>同一监测对象</b>
      {related.map(row=><div key={row.kind} data-level={row.level}>
        <time dateTime={row.at} title={stamp(row.at)}>{clock.format(new Date(row.at))}</time>
        <span>{types[row.kind]}</span><span>{row.text.replace(/^传感器：/,'')}</span>
      </div>)}
    </div>}
    {report&&<div className="ia-actions" role="status">
      <span>{additional?'已有警情':report.linked?'已补入警情':'已上报'}</span>
      <button type="button" className="ia-primary" disabled={locked} onClick={()=>openTask(report.task_id)}>查看警情</button>
    </div>}
    {!!others.length&&<div className="ia-actions">
      <span>同图其他警情</span>
      {others.map((item,i)=><button key={item.task_id} type="button" disabled={locked} onClick={()=>openTask(item.task_id)}>
        {names[i]}{names.indexOf(names[i])!==names.lastIndexOf(names[i])?' '+(i+1):''}</button>)}
    </div>}
    {smoke&&(!report||additional)&&(!active?<small>已留档，需复查当前画面</small>:!confirmation?
      <div className="ia-actions">请重新核对有烟判断{reload}</div>:confirm?
      <div className="ivr-report-confirm">
        <b>{additional?'将为新标记的烟点另建警情，确认上报？':'将这张原图随烟情上报？'}</b>
        <div className="ia-actions">
          <button type="button" className="ia-primary" disabled={locked} onClick={send}>{posting?'正在上报…':additional?'确认另报':'确认上报'}</button>
          <button type="button" disabled={locked} onClick={()=>ask(false)}>取消</button>
        </div>
      </div>:<button type="button" className="ia-primary" disabled={locked} onClick={()=>ask(confirmation)}>
        {additional?'另报新烟点':'上报烟情'}</button>)}
  </section>;
}
