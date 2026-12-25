import React,{useCallback,useEffect,useRef,useState} from 'react';
import {Frame} from './IndustryVideoReview';
import './industry-smoke-review.css';

const names={smoke:'有烟',clear:'未见烟',uncertain:'看不清'};
const time=at=>new Date(at).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});

// Short bursts share a row, never a decision or a report.
function bursts(items){
  const groups=[];
  for(const item of items){
    const group=!item.label&&groups.find(([first])=>!first.label&&first.grant_id===item.grant_id&&
      Math.abs(Date.parse(item.at)-Date.parse(first.at))<=6000);
    if(group)group.push(item);
    else groups.push([item]);
  }
  return groups;
}

export default function SmokeReview({base,requestJSON,requestFile,Photo,locked,openTask,setBusy}){
  const endpoint=base+'/video-watch/smoke-review';
  const [selected,select]=useState(''),[items,replace]=useState([]),[error,warn]=useState('');
  const [attempt,refresh]=useState(0),[pending,retry]=useState(null);
  const [sequence,group]=useState([]),[partial,failed]=useState(false),[more,overflow]=useState(false);
  const serial=useRef(0),writing=useRef(false),sending=useRef(false);
  const withdraw=useCallback(()=>{
    ++serial.current;replace([]);retry(null);group([]);warn('画面或权限已变化');
  },[]);
  const busy=useCallback(value=>{
    sending.current=value;
    setBusy(value);
  },[setBusy]);

  useEffect(()=>{
    let poll,expiry,ctrl;
    function stop(){
      ++serial.current;ctrl?.abort();clearTimeout(poll);clearTimeout(expiry);
    }
    async function read(){
      if(document.hidden)return;
      if(writing.current||sending.current){poll=setTimeout(read,1000);return;}
      const version=++serial.current,start=performance.now();
      ctrl=new AbortController();
      try{
        const result=await requestJSON(endpoint+(selected?'?frame_id='+encodeURIComponent(selected):''),
          {cache:'no-store',signal:ctrl.signal});
        if(version!==serial.current||sending.current)return;
        if(selected&&result.items[0]?.id!==selected){withdraw();return;}
        const remaining=Math.min(...result.items.map(item=>item.expires_in*1000))-(performance.now()-start);
        clearTimeout(expiry);
        if(result.items.length){
          expiry=setTimeout(()=>{
            replace([]);
            if(selected)warn('画面已过期');
            else refresh(n=>n+1);
          },Math.max(0,remaining));
        }
        replace(remaining>0?result.items:[]);warn('');failed(result.partial);overflow(result.more);
      }catch(e){
        if(version!==serial.current||sending.current)return;
        if([401,403,404,409].includes(e?.status)){withdraw();return;}
        clearTimeout(expiry);replace([]);warn('暂时无法读取烟雾疑点');
      }finally{
        if(version===serial.current)poll=setTimeout(read,10000);
      }
    }
    function visibility(){
      stop();replace([]);
      if(!document.hidden)read();
    }
    document.addEventListener('visibilitychange',visibility);read();
    return ()=>{stop();document.removeEventListener('visibilitychange',visibility);};
  },[endpoint,selected,requestJSON,attempt,withdraw]);

  function show(id,ids=sequence){
    ++serial.current;retry(null);replace([]);warn('');group(id?ids:[]);select(id);failed(false);refresh(n=>n+1);
  }
  const frame=selected&&items[0];
  const url=frame&&base+'/video-watch/'+frame.grant_id+'/review';
  async function save(payload){
    if(writing.current||locked||!frame||frame.id!==payload.frame_id)return;
    ++serial.current;writing.current=true;setBusy(true);retry(null);
    try{
      const result=await requestJSON(url,{method:'POST',body:JSON.stringify(payload)});
      if(!result?.ok)throw Error();
    }catch(e){
      if(![400,401,403,404,409,422].includes(e?.status))retry(payload);
      else {withdraw();return;}
    }finally{
      writing.current=false;setBusy(false);
    }
    // Re-read the recorded decision even if the acknowledgement was lost.
    replace([]);refresh(n=>n+1);
  }
  const retrySave=frame&&pending&&(frame.label!==pending.label||
    pending.region&&pending.label==='smoke'&&JSON.stringify(frame.region)!==JSON.stringify(pending.region));
  const index=sequence.indexOf(selected);
  if(!selected&&!items.length&&!error&&!partial)return null;
  return <section className="ivr-review isr-desk" aria-label="烟雾疑点">
    <div className="isr-bar">
      <strong>烟雾疑点</strong>
      {!selected&&more&&<span>优先显示最早待处理的 5 张</span>}
      {selected&&sequence.length>1&&<div className="ia-actions">
        <button type="button" disabled={locked||!!retrySave||index<1} onClick={()=>show(sequence[index-1])}>上一张</button>
        <span>{index+1} / {sequence.length}</span>
        <button type="button" disabled={locked||!!retrySave||index>=sequence.length-1} onClick={()=>show(sequence[index+1])}>下一张</button>
      </div>}
      {selected&&<button type="button" disabled={locked} onClick={()=>show('')}>收起</button>}
    </div>
    {partial&&!error&&<div className="ia-actions" role="alert">部分画面暂时无法核对
      <button type="button" disabled={locked} onClick={()=>refresh(n=>n+1)}>重新读取</button>
    </div>}
    {error?<div className="ia-actions" role="alert">{error}
      <button type="button" disabled={locked} onClick={()=>refresh(n=>n+1)}>重新读取</button>
    </div>:!selected?bursts(items).map(([item,...rest])=><div key={item.id} className="isr-row">
      <b>{item.subject}</b><time dateTime={item.at}>{time(item.at)}</time>
      <span>{item.label==='smoke'?'有烟 · 待上报':rest.length?'连续 '+(rest.length+1)+' 张待核':'同一位置多次出现'}</span>
      <button type="button" disabled={locked} aria-label={'查看画面 · '+item.subject+' '+time(item.at)}
        onClick={()=>show(item.id,[item.id,...rest.map(next=>next.id)])}>查看画面</button>
    </div>):!frame?<span role="status">正在读取画面…</span>:<>
      {retrySave?<div className="ia-actions" role="alert">未能确认保存
        <button type="button" disabled={locked} onClick={()=>save(pending)}>重试保存</button>
        <button type="button" disabled={locked} onClick={()=>retry(null)}>重新判断</button>
      </div>:frame.label&&<span role="status">已保存 · {names[frame.label]}</span>}
      <Frame key={frame.id} focused {...{frame,url,requestJSON,requestFile,Photo,openTask,withdraw}}
        locked={locked||!!retrySave} setBusy={busy}
        submit={fields=>save({...fields,version:frame.version,request_id:crypto.randomUUID()})}/>
    </>}
  </section>;
}
