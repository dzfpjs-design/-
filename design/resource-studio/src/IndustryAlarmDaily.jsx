import React,{useEffect,useRef,useState} from 'react';
import './industry-alarm-daily.css';

const filters={all:'全部',opening:'首报',merged:'并入',pending:'待复核',clear:'未见烟',unseen:'首报无值班回执'};
const zone='Asia/Shanghai';
const dayOf=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'});
const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:zone,hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});

function DisplayTime({item,day}){
  if(item.opening!==true)return '—';
  if(!item.assigned_at)return <span className="ivr-daily-wait">暂无回执</span>;
  const time=new Date(item.assigned_at),date=dayOf.format(time);
  return <time dateTime={item.assigned_at}>{date===day?'':date+' '}{clock.format(time)}</time>;
}

export default function AlarmDaily({endpoint,requestJSON,initial,pageSize,labels,busy,choose,back,close}){
  const [query,request]=useState(initial.query||{filter:'all',offset:0});
  const [result,replace]=useState(null);
  const heading=useRef(null),previousRow=useRef(null);
  const current=result?.query===query?result:null;
  const data=current?.data,day=data?.day||query.day;
  const locked=busy||!current;
  function navigate(changes){
    request({...query,...(day?{day}:{}),offset:0,...changes});
  }
  useEffect(()=>{
    let active=true;
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),12000);
    async function load(){
      try{
        const params=new URLSearchParams(query);
        const value=await requestJSON(endpoint+'/alarms/daily?'+params,{cache:'no-store',signal:controller.signal});
        if(!active)return;
        if(query.day&&value.day!==query.day)throw Error();
        // The last item on a filtered page can disappear on review.
        if(query.offset&&query.offset>=value.total){
          request({...query,offset:Math.max(0,Math.floor((value.total-1)/pageSize))*pageSize});
          return;
        }
        if(value.offset!==query.offset||!value.items.every(row=>row.id&&Number.isSafeInteger(row.position)&&row.position>=0))
          throw Error();
        replace({query,data:value});
      }catch(e){
        if(active)replace({query,error:[401,403,404,409].includes(e?.status)?
          '记录或权限已变化，请重新读取。':'暂时无法读取报警记录。'});
      }finally{
        clearTimeout(timeout);
      }
    }
    load();
    return ()=>{active=false;clearTimeout(timeout);controller.abort()};
  },[endpoint,query,requestJSON,pageSize]);
  useEffect(()=>{
    if(current)(previousRow.current||heading.current)?.scrollIntoView({block:'nearest'});
  },[current]);
  return <section className="ivr-daily" aria-label="按日报警核对">
    <div className="ia-bar" ref={heading}>
      <button type="button" disabled={busy} onClick={back}>返回画面复核</button>
      <button type="button" disabled={busy} onClick={close}>收起画面复核</button>
    </div>
    <div className="ivr-daily-toolbar">
      <strong>已归档报警</strong>
      <div className="ivr-daily-date">
        <button type="button" disabled={locked||!data?.previous} aria-label="上个报警日" title={data?.previous||'上个报警日'}
          onClick={()=>navigate({day:data.previous})}>‹</button>
        <div className="ivr-daily-picker">
          <input type="date" aria-label="登记日期" value={day||''} disabled={busy}
            onChange={e=>{if(e.target.value&&e.target.validity.valid)navigate({day:e.target.value})}}/>
          <span aria-hidden="true">{day?day.replace('-','年').replace('-','月')+'日':'选择日期'}</span>
        </div>
        <button type="button" disabled={locked||!data?.next} aria-label="下个报警日" title={data?.next||'下个报警日'}
          onClick={()=>navigate({day:data.next})}>›</button>
      </div>
      <button type="button" disabled={locked} onClick={()=>navigate({offset:query.offset})}>刷新</button>
    </div>
    {initial.notice&&query===initial.query&&<small role="status">{initial.notice}</small>}
    {!current&&<small role="status">正在读取报警记录…</small>}
    {current?.error&&<div className="ia-bar" role="alert">{current.error}
      <button type="button" disabled={busy} onClick={()=>request({...query})}>重试</button>
    </div>}
    {data&&<>
      <div className="ia-filters" role="group" aria-label="筛选报警">
        {Object.entries(filters).map(([key,title])=><button key={key} type="button" aria-pressed={query.filter===key}
          disabled={busy} onClick={()=>navigate({filter:key})}>{title} {data.counts[key]}</button>)}
      </div>
      {data.total===0?<p>{data.counts.all?'暂无符合条件的报警':'当天没有已归档报警'}</p>:
      <div className="ivr-daily-list">
        <div className="ivr-daily-columns" aria-hidden="true">
          <span>登记时间</span><span>类型</span><span>值班页首次显示</span><span>画面复核</span>
        </div>
        {data.items.map(item=><button className="ivr-daily-row" type="button" disabled={busy} key={item.id}
          ref={query===initial.query&&item.id===initial.returnId?previousRow:null}
          onClick={()=>choose({...query,day},item)}>
          <time dateTime={item.at}>{clock.format(new Date(item.at))}</time>
          <span>{item.opening===true?'首报':item.opening===false?'并入':'待核实'}</span>
          <span className="ivr-daily-display"><span>值班页首次显示 </span><DisplayTime item={item} day={day}/></span>
          <span className={item.label==null?'ivr-daily-wait':''}>{labels[item.label]||'待复核'}</span>
          <span aria-hidden="true">›</span>
        </button>)}
      </div>}
      {data.total>pageSize&&<div className="ia-bar">
        <button type="button" disabled={busy||!query.offset} onClick={()=>navigate({offset:query.offset-pageSize})}>上一页</button>
        <span>{1+Math.floor(query.offset/pageSize)} / {Math.ceil(data.total/pageSize)}</span>
        <button type="button" disabled={busy||query.offset+pageSize>=data.total}
          onClick={()=>navigate({offset:query.offset+pageSize})}>下一页</button>
      </div>}
    </>}
  </section>;
}
