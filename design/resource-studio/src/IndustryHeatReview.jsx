import React,{useCallback,useEffect,useRef,useState} from 'react';
import './industry-heat-review.css';

const choices={verify:'需现场核查',known:'已知热源',uncertain:'暂无法判断'};
const format=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const clock=value=>format.format(new Date(value));
const number=v=>Number.isFinite(v)?v.toFixed(1):'—';
const newer=r=>r.decision&&r.reviewed_observed_at!==r.observed_at;
const title=r=>!r.decision?'待复核':newer(r)?'有新观测':choices[r.decision];

function Scans({rows,label}){
  return <table aria-label={label}><thead><tr><th>观测时间</th><th>中红外亮温</th><th>热红外亮温</th><th>温差</th></tr></thead>
    <tbody>{rows.map(r=><tr key={r.observed_at}><td>{clock(r.observed_at)}</td>
      <td>{number(r.bt07_k)} K</td><td>{number(r.bt13_k)} K</td><td>{number(r.delta_k)} K</td></tr>)}</tbody>
  </table>;
}

function check(data){
  if(!Array.isArray(data?.items)||data.items.some(r=>!r?.id||!Number.isSafeInteger(r.version)||
    typeof r.subject!=='string'||![r.latitude,r.longitude,r.uncertainty_m].every(Number.isFinite)||
    ![r.received_at,r.observed_at].every(t=>Number.isFinite(Date.parse(t)))||
    (r.decision&&(!Object.hasOwn(choices,r.decision)||!Number.isFinite(Date.parse(r.reviewed_at))))||
    [r.scans,...(r.decision?[r.reviewed_scans]:[])].some(a=>!Array.isArray(a)||a.length!==3||
      a.some(s=>!s||!Number.isFinite(Date.parse(s.observed_at))||![s.bt07_k,s.bt13_k,s.delta_k].every(Number.isFinite))))||
    data.items.filter(r=>!r.decision).length!==data.pending)throw Error();
  return data;
}

export default function HeatReview({base,requestJSON,locked}){
  const url=base+'/observation-grants/himawari/reviews';
  const [data,set]=useState(null),[open,select]=useState(null),[choice,pick]=useState('');
  const [error,fail]=useState(''),[notice,say]=useState(''),[busy,work]=useState(false);
  const alive=useRef(false),version=useRef(0),posting=useRef(false),fetching=useRef(false);
  const call=useRef(requestJSON);
  call.current=requestJSON;
  const refresh=useCallback(async(manual=false)=>{
    if(!alive.current||(!manual&&(document.hidden||posting.current||fetching.current)))return;
    const ticket=++version.current;
    fetching.current=true;
    try{
      const d=check(await call.current(url,{cache:'no-store'}));
      if(!alive.current||ticket!==version.current)return;
      set(d);fail('');
      return d;
    }catch(e){
      if(!alive.current||ticket!==version.current)return;
      set(null);select(null);pick('');say('');
      fail([401,403].includes(e?.status)?'卫星复核权限已变化':'卫星观测暂未更新');
    }finally{
      if(ticket===version.current)fetching.current=false;
    }
  },[url]);
  useEffect(()=>{
    alive.current=true;
    const poll=()=>refresh();
    poll();
    const timer=setInterval(poll,30000);
    window.addEventListener('focus',poll);
    document.addEventListener('visibilitychange',poll);
    return ()=>{
      alive.current=false;version.current++;fetching.current=false;
      clearInterval(timer);window.removeEventListener('focus',poll);document.removeEventListener('visibilitychange',poll);
    };
  },[refresh]);
  const item=data?.items.find(x=>x.id===open?.id);
  const stale=!!open&&item?.version!==open.version;
  const first=data?.items[0];
  function show(row){
    select(row?{id:row.id,version:row.version}:null);pick('');say('');
  }
  async function save(){
    if(posting.current||locked||!item||stale||!choice)return;
    posting.current=true;version.current++;work(true);say('');
    let conflict=false,accepted=false;
    try{
      const response=await call.current(url+'/'+item.id,{method:'POST',body:JSON.stringify({decision:choice,version:item.version})});
      accepted=response?.ok===true;
    }catch(e){conflict=e?.status===409;}
    if(!alive.current)return;
    const latest=await refresh(true);
    if(!alive.current)return;
    posting.current=false;work(false);
    if(!latest)return;
    const saved=latest.items.find(x=>x.id===item.id);
    if(!saved){show(null);say('这条热异常已不在当前监测范围，请核对最新观测。');return;}
    if(conflict){pick('');say('记录已变化，请核对最新观测。');return;}
    if(saved.decision===choice&&saved.reviewed_observed_at===item.observed_at&&saved.version!==item.version){
      show(saved);say(accepted?'复核意见已保存':'已核对最新复核意见');
    }else{
      say(accepted?'观测或意见已更新，请重新核对。':'未确认保存结果，请核对后重试。');
    }
  }
  if(error)return <div className="ih-review ih-error" role="status">{error}
    <button disabled={busy} onClick={()=>refresh(true)}>重试</button></div>;
  if(!first&&!open&&!notice)return null;
  const different=data.items.filter(newer).length;
  return <section className="ih-review" aria-label="卫星热异常">
    {first&&<button className={'ih-summary'+(data.pending?' ih-pending':'')} disabled={busy}
      aria-expanded={!!open} onClick={()=>show(open?null:first)}>
      <strong>卫星热异常</strong>
      <span>{data.pending?data.pending+' 处待复核':different?different+' 处有新观测':'已复核'}</span>
      <span>{first.subject} · {clock(first.observed_at)}</span><b>{open?'收起':'查看'}</b>
    </button>}
    {notice&&<p role="status">{notice}{!first&&<button onClick={()=>say('')}>关闭</button>}</p>}
    {open&&<div className="ih-evidence">
      {data.items.length>1&&<label>监测位置<select value={item?.id||''} disabled={busy}
        onChange={e=>show(data.items.find(v=>v.id===e.target.value))}>
        {!item&&<option value="">重新选择</option>}
        {data.items.map(r=><option key={r.id} value={r.id}>{r.subject} · {title(r)} · {clock(r.observed_at)}</option>)}
      </select></label>}
      {stale?<div className="ih-changed" role="status">{item?'观测或复核意见已变化':'原观测已失效'}
        <button disabled={busy} onClick={()=>show(item||first)}>{item||first?'查看最新记录':'关闭'}</button></div>:
      <><div className="ih-place"><strong>{item.subject} · 连续 3 次热异常</strong>
        <span>{Math.abs(item.longitude).toFixed(4)}°{item.longitude>=0?'E':'W'}　{Math.abs(item.latitude).toFixed(4)}°{item.latitude>=0?'N':'S'} · 定位误差约 {Math.round(item.uncertainty_m)} 米</span></div>
        <Scans rows={item.scans} label="最近三次卫星观测"/>
        <div className="ih-meta">接收时间 {clock(item.received_at)}（北京时间）{item.decision&&
          <strong>上次意见　{choices[item.decision]} · {clock(item.reviewed_at)}</strong>}</div>
        {newer(item)&&<details><summary>有新观测，查看上次复核依据</summary>
          <Scans rows={item.reviewed_scans} label="上次复核依据"/></details>}
        <fieldset disabled={locked||busy}><legend>复核意见</legend><div className="ih-choices">
          {Object.entries(choices).map(([k,label])=><button key={k} type="button" aria-pressed={choice===k}
            disabled={!newer(item)&&item.decision===k} onClick={()=>{pick(k);say('');}}>{label}</button>)}
          <button className="ia-primary" disabled={!choice} onClick={save}>{busy?'保存中…':'保存意见'}</button>
        </div></fieldset>
      </>}
    </div>}
  </section>;
}
