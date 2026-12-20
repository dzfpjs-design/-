import React,{useEffect,useRef,useState} from 'react';

const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
const attemptTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
const types={weather:'气象',thermal:'卫星',gap:'卫星',sensor:'烟感'};

export default function HintContext({frame,url,requestJSON,openTask,locked,setBusy,stamp}){
  const [data,show]=useState(null),[attempt,refresh]=useState(0);
  const [confirm,ask]=useState(false),[error,warn]=useState(''),[posting,post]=useState(false);
  const sending=useRef(false);
  const path=url+'/hint/'+frame.id;
  useEffect(()=>{
    const ctrl=new AbortController();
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
        if(!initial&&sending.current){
          poll=setTimeout(()=>read(false),2000);
          return;
        }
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
        show(prev=>prev?.report?{...next,report:prev.report,confirmation:null}:next);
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
  },[path,frame.label,requestJSON,attempt]);
  async function send(){
    if(locked||!confirm||confirm!==data?.confirmation||sending.current)return;
    sending.current=true;post(true);setBusy(true);
    try{
      const report=await requestJSON(path+'/report',{
        method:'POST',body:JSON.stringify({confirmation:confirm})
      });
      if(!report?.task_id)throw Error();
      show(prev=>({...prev,confirmation:null,report}));
    }catch(e){
      warn([401,403,404,409,422].includes(e?.status)?'画面或授权已变化':'上报结果待确认');
    }finally{
      ask(false);sending.current=false;post(false);setBusy(false);
    }
  }
  const reload=<button type="button" disabled={locked} onClick={()=>refresh(i=>i+1)}>重新核对</button>;
  if(error)return <div className="ia-actions" role="alert">{error}{reload}</div>;
  if(!data)return <small role="status">正在核对观测…</small>;
  const {report,related,confirmation,active}=data;
  const smoke=frame.label==='smoke';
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
    {report?<div className="ia-actions" role="status">
      <span>{report.linked?'已补入警情':'已上报'}</span>
      <button type="button" className="ia-primary" disabled={locked} onClick={()=>openTask(report.task_id)}>查看警情</button>
    </div>:smoke&&(!active?<small>已留档，需复查当前画面</small>:!confirmation?
      <div className="ia-actions">请重新核对有烟判断{reload}</div>:confirm?
      <div className="ivr-report-confirm">
        <b>将这张原图随烟情上报？</b>
        <div className="ia-actions">
          <button type="button" className="ia-primary" disabled={locked} onClick={send}>{posting?'正在上报…':'确认上报'}</button>
          <button type="button" disabled={locked} onClick={()=>ask(false)}>取消</button>
        </div>
      </div>:<button type="button" className="ia-primary" disabled={locked} onClick={()=>ask(confirmation)}>上报烟情</button>)}
  </section>;
}
