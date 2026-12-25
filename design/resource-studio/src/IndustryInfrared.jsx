import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {micros} from './fire-onset-delay.mjs';
import './industry-infrared.css';

const side=21,center=220,cell=28;
const bands=[
  {name:'中红外 B07',label:'B07 亮温',low:260,high:330},
  {name:'热红外 B13',label:'B13 亮温',low:240,high:310},
  {name:'双波段温差',label:'B07 − B13',low:-5,high:25}
];
const palette=[[29,38,94],[30,107,162],[65,186,185],[252,218,112],[240,104,47],[161,20,54]];
const missing='#cbd2de';
const gradient='linear-gradient(to right,'+palette.map(color=>'rgb('+color+')').join(',')+')';
const light={day:'白天',night:'夜间',twilight:'晨昏'};
const quality={fixed_source:'邻近固定热源',possibly_obscured:'疑有云层遮挡',suspect:'需复核',
  twilight:'晨昏交界',missing:'观测资料不全',insufficient_background:'周边有效观测不足'};
const day=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
const clock=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hourCycle:'h23',
  hour:'2-digit',minute:'2-digit',second:'2-digit'});

function valid(frame){
  return micros(frame?.observed_at)!==null&&micros(frame.observed13_at)!==null&&
    Object.hasOwn(light,frame.daylight)&&
    (frame.quality==='usable'?typeof frame.anomaly==='boolean':Object.hasOwn(quality,frame.quality))&&
    Array.isArray(frame.grid)&&frame.grid.length===side*side&&
    frame.grid.every(pair=>pair===null||Array.isArray(pair)&&pair.length===2&&pair.every(Number.isFinite));
}

function value(pair,band){
  return band===2?Math.round((pair[0]-pair[1])*100)/100:pair[band];
}

function shade(pair,band){
  if(!pair)return missing;
  const {low,high}=bands[band];
  const position=(value(pair,band)-low)/(high-low)*(palette.length-1);
  const index=Math.min(palette.length-2,Math.max(0,Math.floor(position)));
  const blend=Math.min(1,Math.max(0,position-index));
  return 'rgb('+palette[index].map((v,i)=>Math.round(v+(palette[index+1][i]-v)*blend))+')';
}

function mark(ctx,index,color){
  const x=index%side*cell,y=Math.floor(index/side)*cell;
  ctx.lineWidth=10;ctx.strokeStyle='#152440';
  ctx.strokeRect(x,y,cell,cell);
  ctx.lineWidth=6;ctx.strokeStyle=color;
  ctx.strokeRect(x,y,cell,cell);
}

function move(index,key){
  const row=Math.floor(index/side),col=index%side;
  if(key==='ArrowUp'&&row>0)return index-side;
  if(key==='ArrowDown'&&row<side-1)return index+side;
  if(key==='ArrowLeft'&&col>0)return index-1;
  if(key==='ArrowRight'&&col<side-1)return index+1;
  return index;
}

function draw(ctx,frame,band){
  frame.grid.forEach((pair,i)=>{
    ctx.fillStyle=shade(pair,band);
    ctx.fillRect(i%side*cell,Math.floor(i/side)*cell,cell,cell);
  });
  mark(ctx,center,'#fff');
}

function ImageFrame({label,frame,band,index,select,eventCell}){
  const canvas=useRef(null);
  useLayoutEffect(()=>{
    const ctx=canvas.current.getContext('2d');
    draw(ctx,frame,band);
    if(index!==center)mark(ctx,index,'#ffdb34');
    if(Number.isInteger(eventCell)&&eventCell>=0&&eventCell<side*side&&eventCell!==center){
      ctx.beginPath();
      ctx.arc((eventCell%side+.5)*cell,(Math.floor(eventCell/side)+.5)*cell,7,0,Math.PI*2);
      ctx.fillStyle='#ec2240';ctx.fill();
      ctx.lineWidth=3;ctx.strokeStyle='#fff';ctx.stroke();
    }
  },[frame,band,index,eventCell]);
  function pick(event){
    const area=canvas.current.getBoundingClientRect();
    const col=Math.floor((event.clientX-area.left)*side/area.width);
    const row=Math.floor((event.clientY-area.top)*side/area.height);
    if(row>=0&&row<side&&col>=0&&col<side)select(row*side+col);
  }
  function onKey(event){
    if(event.key==='Home'||event.key.startsWith('Arrow')){
      event.preventDefault();select(event.key==='Home'?center:move(index,event.key));
    }
  }
  const first=new Date(frame.observed_at),second=new Date(frame.observed13_at);
  const sameDay=day.format(first)===day.format(second);
  const pair=frame.grid[index];
  const state=quality[frame.quality]||(frame.anomaly?'检出热异常':'未检出明显热异常');
  return <figure>
    <figcaption>
      <strong>{label}</strong> · {light[frame.daylight]}
      {sameDay&&<span>{day.format(first)}</span>}
      {sameDay&&clock.format(first)===clock.format(second)?<time>{clock.format(first)}</time>:
        [first,second].map((stamp,i)=><time key={i}>{i?'B13':'B07'} {!sameDay&&day.format(stamp)+' '}{clock.format(stamp)}</time>)}
      <span data-attention={frame.quality!=='usable'||frame.anomaly}>监测点 · <span className="ihi-verdict">{state}</span></span>
    </figcaption>
    <canvas tabIndex={0} aria-label={label} aria-describedby="ihi-position" ref={canvas}
      width={cell*side} height={cell*side} onClick={pick} onKeyDown={onKey}/>
    <output aria-label={label+'所选像元'}>
      {bands.map(({label},i)=><span key={i} data-selected={band===i}>
        {label}<b>{pair?value(pair,i).toFixed(2)+' K':'缺测'}</b>
      </span>)}
    </output>
  </figure>;
}

function Comparison({current,previous,incident,eventCell}){
  const separate=incident&&Number.isInteger(eventCell)&&eventCell>=0&&eventCell<side*side&&eventCell!==center;
  const [band,change]=useState(2),[index,select]=useState(separate?eventCell:center);
  const location=!incident?'监测点所在像元':eventCell===center?'监测点与事件在同一像元':
    separate?'监测点所在像元':eventCell===-1?'事件在图外':'事件位置待确认';
  const {low,high}=bands[band];
  const controls={band,index,select,eventCell};
  return <>
    <div className="ihi-bands">
      {bands.map(({name},i)=><button key={name} type="button" aria-pressed={band===i}
        onClick={()=>change(i)}>{name}</button>)}
    </div>
    <div className="ihi-legend">
      <span>≤ {low} K</span><i style={{background:gradient}}/><span>≥ {high} K</span>
      <span><em style={{background:missing}}/>缺测</span>
    </div>
    {!previous&&<p className="ihi-empty">{incident?'仅显示本次观测':'暂无连续的上次观测'}</p>}
    <div className="ihi-grid">
      {previous&&<ImageFrame label="上次观测" frame={previous} {...controls}/>}
      <ImageFrame label="本次观测" frame={current} {...controls}/>
    </div>
    <div className="ihi-position">
      <strong id="ihi-position" aria-live="polite" data-center={index===center}>
        {index===center?location:index===eventCell?'事件所在像元':'周边像元 · 第 '+(Math.floor(index/side)+1)+' 行 '+(index%side+1)+' 列'}
      </strong>
      <div>
        {[['ArrowLeft','←','左'],['ArrowUp','↑','上'],['ArrowDown','↓','下'],['ArrowRight','→','右']].map(([key,icon,text])=>
          <button type="button" key={key} aria-label={'向'+text+'一格'} disabled={move(index,key)===index}
            onClick={()=>select(move(index,key))}>{icon}</button>)}
        {separate&&<button type="button" className="ihi-event" disabled={index===eventCell} onClick={()=>select(eventCell)}>事件位置</button>}
        <button type="button" disabled={index===center} onClick={()=>select(center)}>{separate?'监测点':'回到监测点'}</button>
      </div>
    </div>
  </>;
}

function reviewPair(data,scans){
  // The grid is recorded in hundredths of a kelvin and the table in thousandths.
  const matches=(frame,scan)=>scan&&valid(frame)&&frame.quality==='usable'&&frame.anomaly===true&&
    micros(frame.observed_at)===micros(scan.observed_at)&&frame.grid[center]&&
    Math.abs(frame.grid[center][0]-scan.bt07_k)<=.006&&Math.abs(frame.grid[center][1]-scan.bt13_k)<=.006;
  if(!matches(data?.current,scans.at(-1)))throw Error();
  return {current:data.current,previous:matches(data.previous,scans.at(-2))?data.previous:null};
}

function Preview({frame,label}){
  const canvas=useRef(null);
  useLayoutEffect(()=>draw(canvas.current.getContext('2d'),frame,2),[frame]);
  return <span className="ih-scan">
    <canvas aria-hidden="true" ref={canvas} width={cell*side} height={cell*side}/>
    <time dateTime={frame.observed_at}>{label} {clock.format(new Date(frame.observed_at))}</time>
  </span>;
}

export function ReviewInfrared(props){
  const {requestJSON,path,scans}=props;
  const [pair,show]=useState(null),[open,toggle]=useState(false),[attempt,retry]=useState(0);
  useEffect(()=>{
    let controller,timer;
    function clear(){
      controller?.abort();
      clearTimeout(timer);
    }
    async function load(){
      clear();
      if(document.hidden){show(null);return;}
      controller=new AbortController();
      const {signal}=controller;
      timer=setTimeout(()=>{controller.abort();show(false);},10000);
      try{
        const data=await requestJSON(path,{cache:'no-store',signal});
        if(!signal.aborted)show(reviewPair(data,scans));
      }catch{
        if(!signal.aborted)show(false);
      }finally{
        if(!signal.aborted)clearTimeout(timer);
      }
    }
    load();
    document.addEventListener('visibilitychange',load);
    return ()=>{clear();document.removeEventListener('visibilitychange',load);};
  },[path,requestJSON,scans,attempt]);
  if(pair===null)return <div className="ih-meta" role="status">正在加载红外影像…</div>;
  if(pair===false)return <div className="ih-meta" role="status">红外影像暂不可用
    <button type="button" onClick={()=>{show(null);retry(n=>n+1);}}>重新加载影像</button></div>;
  // Compare the values the operator can read in the table. Keep the original
  // measurements for the pixel viewer and all thermal decisions.
  const tenths=row=>Math.round(Number(row.delta_k.toFixed(1))*10);
  const difference=pair.previous?(tenths(scans.at(-1))-tenths(scans.at(-2)))/10:0;
  return <>
    <button type="button" className="ih-images" aria-label="查看红外影像" aria-haspopup="dialog"
      onClick={()=>toggle(true)}>
      {pair.previous&&<Preview label="上次" frame={pair.previous}/>}
      <Preview label="本次" frame={pair.current}/>
      <span className="ih-trend"><b>双波段温差</b>
        {pair.previous?<span>{difference===0?'与上次持平':(difference>0?'增大 ':'减小 ')+Math.abs(difference).toFixed(1)+' K'}</span>:
          <span>仅本次影像</span>}
        <strong>放大查看</strong></span>
    </button>
    {open&&<Viewer {...props} close={()=>toggle(false)}/>}
  </>;
}

function Viewer({name,point,requestJSON,path,observedAt,close,taskBase,taskId,taskVersion,evidenceToken,scans}){
  const modal=useRef(null);
  const [result,show]=useState(null),[attempt,retry]=useState(0);
  useLayoutEffect(()=>{
    const dialog=modal.current;
    dialog.showModal();
    return ()=>dialog.close();
  },[]);
  useEffect(()=>{
    let controller,timeout,timer;
    function clear(){
      controller?.abort();
      clearTimeout(timeout);
      clearTimeout(timer);
    }
    const unavailable=taskBase?'事件观测已更新或无法查看，请重新打开事件。':'影像已更新或无权查看，请刷新接收状态。';
    async function read(check=false){
      clear();
      if(!check||document.hidden)show(null);
      if(document.hidden)return;
      controller=new AbortController();
      const {signal}=controller;
      timeout=setTimeout(()=>{controller.abort();show({error:'加载超时，请重试。'});},check?10000:20000);
      try{
        // Closed cases have no background task polling. Recheck the same
        // evidence without fetching the archive again or replacing a draft.
        const data=await requestJSON(check?taskBase:path,{cache:'no-store',signal});
        if(signal.aborted)return;
        if(check){
          const evidence=data?.incident_evidence;
          if(data?.id!==taskId||data.version!==taskVersion||evidence?.token!==evidenceToken||
            !evidence.items?.some(row=>row.infrared?.key===point.key&&row.observed_at===observedAt&&
              row.infrared.latitude===point.latitude&&row.infrared.longitude===point.longitude&&row.infrared.event_cell===point.event_cell)){
            show({error:unavailable});return;
          }
        }else{
          if(taskBase&&data.evidence!==evidenceToken){show({error:unavailable});return;}
          if(!valid(data.current)||(observedAt&&micros(observedAt)!==micros(data.current.observed_at))||
            (data.previous!==null&&(!valid(data.previous)||micros(data.previous.observed_at)>=micros(data.current.observed_at))))throw Error();
          show({pair:scans?reviewPair(data,scans):data});
        }
        if(taskBase)timer=setTimeout(()=>read(true),20000);
      }catch(error){
        if(!signal.aborted)show({error:[401,403,404,409,410].includes(error?.status)?
          unavailable:'红外影像加载失败，请重试。'});
      }finally{
        if(!signal.aborted)clearTimeout(timeout);
      }
    }
    const refresh=()=>read();
    refresh();
    document.addEventListener('visibilitychange',refresh);
    return ()=>{clear();document.removeEventListener('visibilitychange',refresh);};
  },[path,observedAt,requestJSON,attempt,taskBase,taskId,taskVersion,evidenceToken,point.key,point.latitude,point.longitude,point.event_cell,scans]);
  return createPortal(<dialog className="ihi-dialog" aria-label="葵花九号红外影像" ref={modal}
    onCancel={e=>e.stopPropagation()} onClose={e=>{if(!e.currentTarget.open)close();}}>
    <div className="ihi-head">
      <h2>葵花九号红外影像</h2>
      <button type="button" onClick={close}>关闭</button>
    </div>
    <p className="ihi-location"><b>{name}</b>　<span>{taskBase?'监测点 ':''}经度 {point.longitude}°</span>　<span>纬度 {point.latitude}°</span>　<span>北京时间</span></p>
    {result?.pair?<Comparison {...result.pair} incident={!!taskBase} eventCell={point.event_cell}/>:result?.error?
      <div className="ihi-loading" role="alert">
        {result.error}
        <button type="button" onClick={()=>{show(null);retry(n=>n+1);}}>重新加载</button>
      </div>:<div className="ihi-loading" role="status">正在加载红外影像…</div>}
  </dialog>,document.body);
}

export default function IndustryInfrared(props){
  const [open,toggle]=useState(false);
  return <>
    <button type="button" aria-haspopup="dialog" onClick={()=>toggle(true)}>查看红外影像</button>
    {open&&<Viewer {...props} close={()=>toggle(false)}/>}
  </>;
}
