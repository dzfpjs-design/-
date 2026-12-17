import React,{useEffect,useState} from 'react';

const states={
  active:'服务已连接',offline:'等待服务连接',inactive:'未启用',
  unavailable:'服务接入已失效',invalid:'授权已变化，请停用后重新核对',
  waiting:'待核对设备回执'
};
const actions={plan:'规划航线',start:'起飞',return:'返航',finish:'结束任务'};
const progress={queued:'等待领取',claimed:'等待设备回执',cancelled:'待核对安全状态',
  planned:'已规划航线',flying:'已回报起飞',landed:'已回报降落'};
const displayTime=stamp=>new Date(stamp).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});

export default function IndustryAircraftGateway({base,requestJSON,locked,onBusy}){
  const [reload,retry]=useState(0),[saved,setSaved]=useState(null),[choice,choose]=useState('');
  const [confirm,ask]=useState(false),[error,warn]=useState(''),[busy,writing]=useState(false);
  const url=base+'/aircraft-gateway';
  useEffect(()=>{
    const controller=new AbortController();
    setSaved(null);warn('');ask(false);
    requestJSON(url,{cache:'no-store',signal:controller.signal}).then(v=>{
      if(!controller.signal.aborted){
        setSaved(v);
        choose(v.enabled?v.selected||'':v.options.length===1?v.options[0].id:'');
      }
    }).catch(()=>{if(!controller.signal.aborted)warn('暂时无法读取飞行服务。');});
    return ()=>controller.abort();
  },[url,requestJSON,reload]);
  async function submit(){
    if(locked||busy||!saved)return;
    const enabled=!saved.enabled;
    writing(true);onBusy?.(true);warn('');
    try{
      const data={enabled,revision:saved.revision,release_id:saved.release_id,
        ...(enabled?{service_id:choice}:{}),request_id:crypto.randomUUID()};
      await requestJSON(url,{method:'POST',body:JSON.stringify(data)});
      const current=await requestJSON(url,{cache:'no-store'});
      if(current.enabled!==enabled||current.release_id!==data.release_id||
        current.revision!==data.revision+1||(enabled&&current.selected!==choice))throw Error();
      setSaved(current);choose(enabled?choice:'');ask(false);
    }catch(e){
      warn(e.status===409&&typeof e.detail==='string'?e.detail:'暂时无法核对办理结果，请重新读取。');
      setSaved(null);ask(false);
    }finally{onBusy?.(false);writing(false);}
  }
  if(error)return <p role="alert">{error} <button onClick={()=>retry(n=>n+1)}>重新读取</button></p>;
  if(!saved)return <p role="status">正在核对飞行服务…</p>;
  const selected=saved.options.find(o=>o.id===choice);
  const off=locked||busy;
  return <section aria-label="飞行服务授权">
    <div className="ia-bar">
      <strong>{states[saved.status]}</strong>
      <button disabled={off} onClick={()=>retry(n=>n+1)}>更新状态</button>
    </div>
    {saved.last_seen&&<small>最近连接　{displayTime(saved.last_seen)}</small>}
    {saved.pending&&<p className="ia-warn">《{saved.pending.title}》 · {actions[saved.pending.action]} · {progress[saved.pending.status]||'等待设备回执'}</p>}
    {saved.enabled?<p className="ia-route">{saved.label} · 第 {saved.version} 版</p>:
      saved.pending?<p className="ia-route">已停止派发，请在设备端核对任务是否安全结束。</p>:
      !saved.options.length?<p className="ia-route">暂无可授权的飞行服务，请联系运维人员接入。</p>:
      <label>选择服务<select aria-label="选择飞行服务" disabled={off||confirm} value={choice}
        onChange={e=>choose(e.target.value)}>
        <option value="">请选择</option>
        {saved.options.map(o=><option key={o.id} value={o.id}>{o.name}</option>)}
      </select></label>}
    {saved.route&&<div>
      <b>{saved.route.home}</b> · {saved.route.stops} 个航点 · {saved.route.legs} 条核准航段
      <div><small>授权至 {displayTime(saved.route.valid_until)}</small></div>
      {saved.route.reason?<p className="ia-warn">{saved.route.reason}</p>:
        <small>飞行条件更新于 {displayTime(saved.route.measured_at)}</small>}
    </div>}
    {confirm&&<p className="ia-warn">{saved.enabled?'停用后不再接收新指令。在途任务请到设备端确认安全结束。':
      '允许第 '+saved.version+' 版应用的调度签收人通过'+selected.name+'申请航线、起飞、返航和结束任务？'}</p>}
    <div className="ia-actions">
      {confirm?<><button disabled={off} onClick={()=>ask(false)}>取消</button>
        <button disabled={off} className="ia-primary" onClick={submit}>{busy?'正在保存…':saved.enabled?'确认停用':'确认授权'}</button></>:
        saved.enabled?<button disabled={off} onClick={()=>ask(true)}>停用服务</button>:
        saved.options.length>0&&<button className="ia-primary" disabled={off||!selected} onClick={()=>ask(true)}>启用服务</button>}
    </div>
  </section>;
}
