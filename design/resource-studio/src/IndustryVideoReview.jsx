import React,{useEffect,useRef,useState} from 'react';
import './industry-video-review.css';

const labels={smoke:'有烟',clear:'未见烟',uncertain:'看不清'};
const views={pending:'待复核',reviewed:'已复核'};
const saved={authorize:'已允许本机学习',revoke:'已撤销学习授权',publish:'已启用补查方案',rollback:'已回退'};
const pageSize=20;
const stamp=value=>new Date(value).toLocaleString('zh-CN',{
  timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false,
});

function Candidate({data,blocked,confirm,ask,save}){
  const {candidate,active,note,previous}=data;
  const learning=data.learning===true;
  const permission=learning?'revoke':'authorize';
  const canPublish=candidate?.recommended&&!candidate.active;
  return <section className="ivr-model" aria-label="本机位补查">
    <div className="ia-bar">
      {confirm===permission?<><p>{learning?'撤销后将停用本机位的学习方案，保留复核记录。':
        '允许本机使用这个机位已确认有烟或未见烟的画面学习？'}</p>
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
    {learning&&confirm!==permission&&(candidate||active)?<>
    <div className="ia-bar"><b>补查建议</b>
      <span>{active?'已启用':canPublish?'可启用':'暂不建议启用'}</span>
    </div>
    {candidate&&<details>
      <summary>查看复核效果</summary>
      <table>
        <thead><tr><th>复核事件</th><th>原方案</th><th>补查方案</th></tr></thead>
        <tbody>
          <tr><th>发现烟雾</th><td>{candidate.baseline_hits} / {candidate.holdout_positive}</td><td>{candidate.candidate_hits} / {candidate.holdout_positive}</td></tr>
          <tr><th>无烟误判</th><td>{candidate.baseline_false} / {candidate.holdout_negative}</td><td>{candidate.candidate_false} / {candidate.holdout_negative}</td></tr>
        </tbody>
      </table>
      <small>用于学习的事件　有烟 {candidate.train_positive} 起 · 无烟 {candidate.train_negative} 起</small>
    </details>}
    {note&&<small>{note}</small>}
    {confirm&&<p>{confirm==='publish'?'将新补查方案用于这个机位？':
      previous?'退回上一版补查方案？':'停止使用这个机位的新补查方案？'}</p>}
    <div className="ia-actions">
      {confirm?<><button type="button" disabled={blocked} onClick={()=>ask('')}>取消</button>
        <button type="button" className="ia-primary" disabled={blocked||(confirm==='publish'?!canPublish:!active)}
          onClick={()=>save({action:confirm})}>{confirm==='publish'?'确认启用':'确认退回'}</button></>:
        <>{active&&<button type="button" disabled={blocked} onClick={()=>ask('rollback')}>{previous?'退回上一版':'退回原方案'}</button>}
          {canPublish&&<button type="button" className="ia-primary" disabled={blocked}
            onClick={()=>ask('publish')}>{active?'更新补查方案':'启用补查方案'}</button>}</>}
    </div>
    </>:learning&&!confirm&&note&&<small>{note}</small>}
  </section>;
}

function Frame({frame,url,requestFile,Photo,locked,submit}){
  const [ready,allow]=useState(false);
  const votes=modal=><div className="ivr-vote" role="group" aria-label="画面判断">
    {Object.entries(labels).map(([label,title])=><button key={label} type="button"
      aria-pressed={label===frame.label} disabled={locked||(!modal&&!ready)||label===frame.label}
      onClick={()=>{
        if(modal)modal();
        submit({action:'label',frame_id:frame.id,label});
      }}>{title}</button>)}
  </div>;
  return <div className="ivr-frame">
    <div onLoadCapture={e=>{
        if(e.target.matches('img')&&!e.target.closest('.ia-photo > dialog'))allow(true);
      }}
      onErrorCapture={e=>{
        if(e.target.matches('img')&&!e.target.closest('.ia-photo > dialog'))allow(false);
      }}>
      <Photo url={url+'/'+frame.id} requestFile={requestFile} label="归档画面" renderActions={votes}/>
    </div>
    <div className="ivr-verdict">
      <b>{frame.subject}</b>
      <time dateTime={frame.at}>{stamp(frame.at)}</time>
      {frame.field&&<p>现场核查　{frame.field}</p>}
      <small>烟雾分值 {Math.round(frame.score*1000)/10}%　{frame.reason}</small>
      {votes(null)}
    </div>
  </div>;
}

function Queue({endpoint,requestJSON,requestFile,Photo,busy,setBusy}){
  const [view,change]=useState('pending'), [index,position]=useState(0);
  const [data,replace]=useState(null), [confirm,ask]=useState(''), [error,warn]=useState('');
  const [notice,say]=useState(''), [retry,retryWith]=useState(null), [loading,wait]=useState(true);
  const serial=useRef(0), writing=useRef(false);
  const offset=Math.floor(index/pageSize)*pageSize;
  const count=data?.[view]||0, frame=data?.frames[index-offset];
  const blocked=busy||loading||!!retry||!!error;
  async function read(tab,requested){
    const generation=++serial.current;
    wait(true);warn('');ask('');retryWith(null);
    try{
      let next=requested;
      for(let attempts=0;attempts<3;attempts++){
        const start=Math.floor(next/pageSize)*pageSize;
        const route=endpoint+'?view='+tab+(start?'&offset='+start:'');
        const reply=await requestJSON(route,{cache:'no-store'});
        if(serial.current!==generation)return;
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
    read('pending',0);
    return ()=>{serial.current++;};
  },[endpoint]);
  function navigate(tab,next){
    if(blocked)return;
    say('');ask('');
    if(tab===view&&next>=offset&&next<offset+data.frames.length)position(next);
    else read(tab,next);
  }
  async function send(payload){
    if(writing.current)return;
    const generation=++serial.current;
    writing.current=true;setBusy(true);warn('');say('');ask('');
    try{
      const response=await requestJSON(endpoint,{method:'POST',body:JSON.stringify(payload)});
      if(serial.current!==generation)return;
      if(!response?.ok)throw Error();
      say(payload.action==='label'?'已保存 · '+labels[payload.label]:saved[payload.action]);
      await read(view,index);
    }catch(e){
      if(serial.current!==generation)return;
      if([401,403,404,409,422].includes(e?.status)){
        replace(null);retryWith(null);warn('记录或权限已变化，请重新读取。');
      }else{
        retryWith(payload);warn('保存结果待确认。');
      }
    }finally{
      writing.current=false;setBusy(false);
    }
  }
  const submit=fields=>send({version:data.version,request_id:crypto.randomUUID(),...fields});
  return <>
    {data&&<div className="ia-bar">
      <div className="ia-actions">
        {Object.entries(views).map(([key,label])=><button key={key} type="button" disabled={blocked}
          aria-pressed={key===view} onClick={()=>navigate(key,0)}>{label} {data[key]}</button>)}
      </div>
      <button type="button" disabled={blocked} onClick={()=>{say('');read(view,index);}}>刷新</button>
    </div>}
    {notice&&<small role="status">{notice}</small>}
    {loading&&<small role="status">正在读取画面…</small>}
    {error&&<div role="alert">{error}
      {retry&&<button type="button" disabled={busy} onClick={()=>send(retry)}>重试保存</button>}
      <button type="button" disabled={busy} onClick={()=>read(view,index)}>重新读取</button></div>}
    {data&&!loading&&frame&&<>
      <Frame key={frame.id} locked={blocked||!!confirm} url={endpoint} {...{frame,requestFile,Photo,submit}}/>
      <div className="ia-bar">
        <button type="button" disabled={blocked||!index} onClick={()=>navigate(view,index-1)}>上一张</button>
        <small>{index+1} / {count}</small>
        <button type="button" disabled={blocked||index+1>=count} onClick={()=>navigate(view,index+1)}>下一张</button>
      </div>
    </>}
    {data&&!loading&&!frame&&!error&&<p>{view==='pending'?'暂无待复核画面':'暂无复核记录'}</p>}
    {data&&!loading&&<Candidate {...{data,blocked,confirm,ask}} save={submit}/>}
  </>;
}

export default function IndustryVideoReview({row,url,...rest}){
  const [opened,toggle]=useState(false);
  const endpoint=url+'/'+row.grant_id+'/review';
  return <section className="ivr-review" aria-label="画面复核">
    <button className="ivr-toggle" type="button" disabled={rest.busy} aria-expanded={opened}
      onClick={()=>toggle(!opened)}>{opened?'收起画面复核':'复核已归档画面'}</button>
    {opened&&<Queue key={endpoint} endpoint={endpoint} {...rest}/>}
  </section>;
}
