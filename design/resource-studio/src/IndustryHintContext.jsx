import React,{useEffect,useRef,useState} from 'react';

const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false});
const types={weather:'气象',thermal:'卫星',gap:'卫星',sensor:'烟感'};

export default function HintContext({frame,url,requestJSON,openTask,locked,setBusy,stamp}){
  const [data,show]=useState(null),[attempt,refresh]=useState(0);
  const [confirm,ask]=useState(false),[error,warn]=useState(''),[posting,post]=useState(false);
  const sending=useRef(false);
  const path=url+'/hint/'+frame.id;
  useEffect(()=>{
    const ctrl=new AbortController();
    let timer;
    show(null);warn('');ask(false);
    requestJSON(path+'/context',{signal:ctrl.signal,cache:'no-store'}).then(result=>{
      if(ctrl.signal.aborted)return;
      show(result);
      if(result.active)timer=setTimeout(()=>{
        ask(false);
        show(prev=>prev&&{...prev,related:[],active:false,confirmation:null});
      },result.expires_in*1000);
    }).catch(()=>{if(!ctrl.signal.aborted)warn('暂时无法核对观测');});
    return ()=>{ctrl.abort();clearTimeout(timer);};
  },[path,frame.label,requestJSON,attempt]);
  async function send(){
    if(locked||!confirm||!data?.confirmation||sending.current)return;
    sending.current=true;post(true);setBusy(true);
    try{
      const report=await requestJSON(path+'/report',{
        method:'POST',body:JSON.stringify({confirmation:data.confirmation})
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
  if(!related.length&&!smoke&&!report)return null;
  return <section className="ivr-context" aria-label="烟情核对">
    {!!related.length&&<div className="ivr-related">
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
      </div>:<button type="button" className="ia-primary" disabled={locked} onClick={()=>ask(true)}>上报烟情</button>)}
  </section>;
}
