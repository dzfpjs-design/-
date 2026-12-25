import React,{useCallback,useEffect,useRef,useState} from 'react';
import {ReviewInfrared} from './IndustryInfrared';
import './industry-heat-review.css';

const choices={verify:'需现场核查',known:'已知热源',uncertain:'暂无法判断'};
const format=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const clock=value=>format.format(new Date(value));
const number=v=>Number.isFinite(v)?v.toFixed(1):'—';
const newer=r=>r.decision&&r.reviewed_observed_at!==r.observed_at;
const outcomes={hot:'热异常再次出现',quiet:'本次未见热异常',limited:'复测仍受限'};
const latest=r=>r.follow_up?.checks.at(-1);
const observed=r=>latest(r)?.observed_at||r.interrupted_at||r.observed_at;
const title=r=>r.follow_up?outcomes[latest(r).state]:r.interrupted_at?'复测受限':r.recent?'待复测':
  !r.decision?'待复核':newer(r)?'有新观测':choices[r.decision];
const followKey=({follow_up:f})=>f&&JSON.stringify([f.previous_at,f.interrupted_at,f.reason,
  f.checks.map(c=>[c.observed_at,c.state])]);

function validFollow(row){
  const f=row.follow_up;
  if(f==null)return true;
  if(typeof f.reason!=='string'||!f.reason.trim()||!Array.isArray(f.checks)||![1,2].includes(f.checks.length)||
    f.checks.some(c=>!c||!Object.hasOwn(outcomes,c.state)))return false;
  const times=[f.previous_at,f.interrupted_at,...f.checks.map(c=>c.observed_at)].map(t=>Date.parse(t));
  if(!times.every((time,i)=>Number.isFinite(time)&&(!i||time>times[i-1])))return false;
  if(row.interrupted_at)return latest(row).state!=='hot'&&times[0]===Date.parse(row.observed_at)&&
    times[1]===Date.parse(row.interrupted_at);
  return latest(row).state==='hot'&&times.at(-1)===Date.parse(row.observed_at)&&row.scans.length===1;
}

function FollowUp({row}){
  const {checks,reason,interrupted_at,previous_at}=row.follow_up;
  const last=latest(row);
  return <section className="ih-follow" data-state={last.state} aria-label="卫星复测记录">
    <div className="ih-latest"><strong>{outcomes[last.state]}</strong>
      <time dateTime={last.observed_at}>{clock(last.observed_at)}</time></div>
    {checks.length===2&&<div>
      <span>{checks[0].state==='quiet'?'未见热异常':checks[0].state==='limited'?'复测受限':'热异常'}</span>
      <time dateTime={checks[0].observed_at}>{clock(checks[0].observed_at)}</time></div>}
    <div><span>观测受限</span><time dateTime={interrupted_at}>{clock(interrupted_at)}</time>
      <span className="ih-reason">{reason}</span></div>
    <div><span>上次热异常</span><time dateTime={previous_at}>{clock(previous_at)}</time></div>
  </section>;
}

function Scans({rows,label}){
  return <table aria-label={label}><thead><tr><th>观测时间</th><th>中红外亮温</th><th>热红外亮温</th><th>温差</th></tr></thead>
    <tbody>{rows.map(r=><tr key={r.observed_at}><td>{clock(r.observed_at)}</td>
      <td>{number(r.bt07_k)} K</td><td>{number(r.bt13_k)} K</td><td>{number(r.delta_k)} K</td></tr>)}</tbody>
  </table>;
}

function validReview(r){
  if(!r.decision)return true;
  return Object.hasOwn(choices,r.decision)&&Number.isFinite(Date.parse(r.reviewed_at))&&
    Array.isArray(r.reviewed_scans)&&r.reviewed_scans.length===3&&
    r.reviewed_scans.every(s=>Number.isFinite(Date.parse(s?.observed_at))&&
      [s.bt07_k,s.bt13_k,s.delta_k].every(Number.isFinite))&&r.reviewed_observed_at===r.reviewed_scans.at(-1).observed_at;
}

function check(data){
  if(!Array.isArray(data?.items)||data.items.some(r=>!r?.id||!Number.isSafeInteger(r.version)||
    typeof r.subject!=='string'||![r.latitude,r.longitude,r.uncertainty_m].every(Number.isFinite)||
    ![r.received_at,r.observed_at].every(t=>Number.isFinite(Date.parse(t)))||
    !validReview(r)||!Array.isArray(r.scans)||r.scans.length!==3||
    r.scans.some(s=>!s||!Number.isFinite(Date.parse(s.observed_at))||![s.bt07_k,s.bt13_k,s.delta_k].every(Number.isFinite)))||
    data.items.filter(r=>!r.decision).length!==data.pending)throw Error();
  const interrupted=data.interrupted===undefined?[]:data.interrupted;
  if(!Array.isArray(data.recent)||!Array.isArray(interrupted)||
    data.items.some(r=>r.follow_up!=null)||[...data.items,...data.recent].some(r=>r?.interrupted_at!=null)||
    interrupted.some(r=>!Number.isFinite(Date.parse(r?.interrupted_at))||
      Date.parse(r.interrupted_at)<=Date.parse(r.observed_at)||typeof r.reason!=='string'||!r.reason.trim())||
    [...data.recent,...interrupted].some(r=>!r?.id||r.version!=null||
    typeof r.subject!=='string'||![r.latitude,r.longitude,r.uncertainty_m].every(Number.isFinite)||
    ![r.received_at,r.observed_at].every(t=>Number.isFinite(Date.parse(t)))||
    !Array.isArray(r.scans)||r.scans.at(-1)?.observed_at!==r.observed_at||!validFollow(r)||
    (r.scans.length===3?(!r.interrupted_at||r.follow_up||!validReview(r)):(![1,2].includes(r.scans.length)||r.decision))||
    r.scans.some(s=>!Number.isFinite(Date.parse(s?.observed_at))||![s.bt07_k,s.bt13_k,s.delta_k].every(Number.isFinite))))throw Error();
  const monitoring=[...data.recent,...interrupted].map(r=>({...r,recent:true}));
  if(monitoring.some(r=>r.follow_up))monitoring.sort((a,b)=>Date.parse(observed(b))-Date.parse(observed(a)));
  const rows=[...data.items.filter(r=>!r.decision||newer(r)),...monitoring,...data.items.filter(r=>r.decision&&!newer(r))];
  if(new Set(rows.map(r=>r.id)).size!==rows.length)throw Error();
  return {...data,interrupted,rows};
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
      const d=check(await call.current(url+'?include_recent=true&include_interrupted=true',{cache:'no-store'}));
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
  const item=data?.rows.find(x=>x.id===open?.id);
  // A restricted repeat keeps the prior observation ID and has no review version.
  const stale=!!open&&(!item||item.version!==open.version||item.observed_at!==open.observed_at||
    item.interrupted_at!==open.interrupted_at||followKey(item)!==open.follow);
  const first=data?.rows[0];
  function show(row){
    select(row?{id:row.id,version:row.version,recent:row.recent,observed_at:row.observed_at,
      interrupted_at:row.interrupted_at,follow:followKey(row)}:null);pick('');say('');
  }
  async function save(){
    if(posting.current||locked||!item||item.recent||stale||!choice)return;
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
  const totals=[data.pending&&data.pending+' 处待复核',different&&different+' 处有新观测',
    ...[outcomes.hot,'待复测','复测受限',outcomes.limited,outcomes.quiet].map(label=>{
      const count=data.rows.filter(r=>r.recent&&title(r)===label).length;
      return count&&count+' 处'+label;
    })].filter(Boolean).join(' · ');
  return <section className="ih-review" aria-label="卫星热异常">
    {first&&<button className={'ih-summary'+(data.pending?' ih-pending':'')} disabled={busy}
      aria-expanded={!!open} onClick={()=>show(open?null:first)}>
      <strong>卫星热异常</strong>
      <span>{totals||'已复核'}</span>
      <span>{first.subject} · {clock(observed(first))}</span><b>{open?'收起':'查看'}</b>
    </button>}
    {notice&&<p role="status">{notice}{!first&&<button onClick={()=>say('')}>关闭</button>}</p>}
    {open&&<div className="ih-evidence">
      {data.rows.length>1&&<label>监测位置<select value={item?.id||''} disabled={busy}
        onChange={e=>show(data.rows.find(v=>v.id===e.target.value))}>
        {!item&&<option value="">重新选择</option>}
        {data.rows.map(r=><option key={r.id} value={r.id}>{r.subject} · {title(r)} · {clock(observed(r))}</option>)}
      </select></label>}
      {stale?<div className="ih-changed" role="status">{open.interrupted_at?'复测记录已更新':open.recent?'待复测记录已更新':item?'观测或复核意见已变化':'原观测已失效'}
        <button disabled={busy} onClick={()=>show(item||first)}>{item||first?'查看最新记录':'关闭'}</button></div>:
      <><div className="ih-place"><strong>{item.subject} · {item.follow_up?'卫星复测（北京时间）':item.interrupted_at?'复测受限':item.recent?
          (item.scans.length===1?'单次热异常':'连续 2 次热异常'):'连续 3 次热异常'}</strong>
        <span>{Math.abs(item.longitude).toFixed(4)}°{item.longitude>=0?'E':'W'}　{Math.abs(item.latitude).toFixed(4)}°{item.latitude>=0?'N':'S'} · 像元半径约 {Math.round(item.uncertainty_m)} 米</span></div>
        {item.follow_up?<><FollowUp row={item}/>
          <Scans rows={item.scans} label={item.interrupted_at?'上次热异常观测':'待复测观测'}/>
          {!item.interrupted_at&&<div className="ih-meta">单次热异常 · 待复测　接收时间 {clock(item.received_at)}</div>}
        </>:item.interrupted_at?<section className="ih-interrupted" aria-label="复测受限">
          <div><strong>本次复测受限</strong><time dateTime={item.interrupted_at}>{clock(item.interrupted_at)}</time>
            <span>{item.reason}</span></div>
          <div><strong>上次热异常</strong><time dateTime={item.observed_at}>{clock(item.observed_at)}</time>
            <span>北京时间</span></div>
          <Scans rows={item.scans} label="上次热异常观测"/>
          {item.decision&&<div className="ih-meta"><strong>上次意见　{choices[item.decision]} · {clock(item.reviewed_at)}</strong></div>}
        </section>:<>
          {item.infrared&&<ReviewInfrared key={item.infrared} requestJSON={requestJSON}
            name={item.subject} point={item} observedAt={item.observed_at} scans={item.scans}
            path={base+'/observation-grants/himawari/'+encodeURIComponent(item.infrared)+'/images'}/>}
          <Scans rows={item.scans} label={item.recent?'待复测观测':'最近三次卫星观测'}/>
          <div className="ih-meta">接收时间 {clock(item.received_at)}（北京时间）{item.decision&&
            <strong>上次意见　{choices[item.decision]} · {clock(item.reviewed_at)}</strong>}</div>
        </>}
        {newer(item)&&<details><summary>{item.interrupted_at?'查看上次复核依据':'有新观测，查看上次复核依据'}</summary>
          <Scans rows={item.reviewed_scans} label="上次复核依据"/></details>}
        {!item.recent&&<fieldset disabled={locked||busy}><legend>复核意见</legend><div className="ih-choices">
          {Object.entries(choices).map(([k,label])=><button key={k} type="button" aria-pressed={choice===k}
            disabled={!newer(item)&&item.decision===k} onClick={()=>{pick(k);say('');}}>{label}</button>)}
          <button className="ia-primary" disabled={!choice} onClick={save}>{busy?'保存中…':'保存意见'}</button>
        </div></fieldset>}
      </>}
    </div>}
  </section>;
}
