import React,{useEffect,useRef,useState} from 'react';
import {crop} from './IndustrySmokeFocus';
import './industry-hint-history.css';

function validBox(box){
  return Array.isArray(box)&&box.length===4&&box.every(v=>Number.isFinite(v)&&v>=0&&v<=1)
    &&box[0]<box[2]&&box[1]<box[3];
}

function entries(response,observedAt,cue){
  const {matches,limited}=response;
  if(!Array.isArray(matches)||matches.length>2||typeof limited!=='boolean')throw Error();
  const seen=new Set(),rows=[];
  for(const {at,box,image,label} of matches){
    if(typeof at!=='string'||!(Date.parse(at)<Date.parse(observedAt))||!validBox(box)||
       !['smoke','clear'].includes(label)||typeof image!=='string'||
       !/^[a-f0-9]{64}$/.test(image)||seen.has(image))throw Error();
    seen.add(image);
    rows.push({at,box,image,label});
  }
  rows.sort((a,b)=>Date.parse(b.at)-Date.parse(a.at));
  return rows.length?[{at:observedAt,box:cue},...rows]:[];
}

const percent=n=>100*n+'%';

function Picture({item,current,alarm,view,stamp,failed,revealed,aspect}){
  const {src,at,box,ratio,label}=item;
  const [l,t,r,b]=box;
  const {x,y,scale}=view;
  const past=revealed?(label==='smoke'?'当次有烟':'当次未见烟'):'往日画面';
  return <figure data-current={current}>
    <figcaption>
      <b>{current?(alarm?'本次报警':'本次待复核'):past}</b>
      <time dateTime={at}>{stamp(at,true)}</time>
    </figcaption>
    <div className="ivh-scene">
      <div className="ivh-image" style={{width:percent(Math.min(1,ratio/aspect))}}>
        <img src={src} alt={current?'本次画面':'往日画面'} onError={failed} draggable={false}
          style={{transform:'translate('+percent(x)+','+percent(y)+') scale('+scale+')'}}/>
        <span aria-hidden="true" style={{left:percent(x+l*scale),top:percent(y+t*scale),
          width:percent((r-l)*scale),height:percent((b-t)*scale)}}/>
      </div>
    </div>
  </figure>;
}

function Viewer({items,alarm,stamp,close,failed}){
  const [zoom,magnify]=useState(true),[revealed,reveal]=useState(false);
  const [selected,select]=useState(null);
  const stacked=selected!==null;
  // One camera viewport for the whole set. Recentering each observation on
  // its own box would make a moving plume appear stationary.
  const bounds=[0,1,2,3].map(i=>(i<2?Math.min:Math.max)(...items.map(item=>item.box[i])));
  const focus=crop(bounds,true),view=zoom?focus:crop(bounds,false);
  const aspect=items[0].ratio;
  return <>
    <div className="ivh-head">
      <h3>往日对照</h3>
      <div className="ivh-tools">
        <button type="button" onClick={()=>reveal(!revealed)}>{revealed?'隐藏结论':'查看当时结论'}</button>
        {focus.scale>1&&<button type="button" onClick={()=>magnify(!zoom)}>{zoom?'查看全图':'放大疑点'}</button>}
      </div>
      <button type="button" onClick={()=>select(stacked?null:0)}>{stacked?'并排对照':'叠放对照'}</button>
      <button type="button" onClick={close}>关闭对照</button>
    </div>
    {stacked&&<div className="ivh-switch" role="group" aria-label="选择对照画面">
      {items.map((item,i)=><button key={item.src} type="button" aria-pressed={i===selected}
        onClick={()=>select(i)}>{i?'往日 '+i:'本次'}</button>)}
    </div>}
    <div className="ivh-images" data-stacked={stacked}
      style={{'--ivh-count':stacked?1:items.length,'--ivh-ratio':aspect}}>
      {items.map((item,i)=>(!stacked||i===selected)&&<Picture key={item.src} current={!i}
        {...{item,stamp,alarm,view,failed,revealed,aspect}}/>)}
    </div>
  </>;
}

function Comparison({current,at,box,alarm,requestJSON,requestFile,stamp,again,close}){
  const [data,show]=useState(null);
  // Polling a task can replace the frame object without changing the picture.
  const [left,top,right,bottom]=box;
  useEffect(()=>{
    const controller=new AbortController();
    const options={signal:controller.signal,cache:'no-store'};
    const sources=[];
    let timer,check;
    function dispose(){
      controller.abort();
      clearTimeout(timer);
      clearTimeout(check);
      sources.forEach(src=>URL.revokeObjectURL(src));
    }
    function failed(){
      if(controller.signal.aborted)return;
      dispose();
      show({failed:true});
    }
    timer=setTimeout(failed,15000);
    show(null);
    async function load(){
      const response=await requestJSON(current+'/history',options);
      if(controller.signal.aborted)return;
      // The opaque image keys belong to this frame and this lookup only.
      // Publish all images together, never reuse a previous lookup on retry.
      const rows=entries(response,at,[left,top,right,bottom]);
      const items=await Promise.all(rows.map(async ({at,box,image,label})=>{
        const reply=await requestFile(image?current+'/history/'+image:current,options);
        if(!reply.ok)throw Error();
        const blob=await reply.blob();
        if(controller.signal.aborted||blob.type.split(';')[0]!=='image/jpeg')throw Error();
        const photo=new Image();
        photo.src=URL.createObjectURL(blob);
        sources.push(photo.src);
        await photo.decode();
        return {at,box,label,src:photo.src,ratio:photo.naturalWidth/photo.naturalHeight};
      }));
      if(controller.signal.aborted)return;
      clearTimeout(timer);
      show({items,limited:response.limited});
      // Open comparisons can outlive a review correction or a change of access.
      async function refresh(){
        timer=setTimeout(failed,6000);
        const updated=await requestJSON(current+'/history',options);
        if(controller.signal.aborted)return;
        clearTimeout(timer);
        const fresh=entries(updated,at,[left,top,right,bottom]);
        if(updated.limited!==response.limited||JSON.stringify(fresh)!==JSON.stringify(rows)){
          dispose();
          show({changed:true});
          return;
        }
        check=setTimeout(()=>refresh().catch(failed),15000);
      }
      if(items.length)check=setTimeout(()=>refresh().catch(failed),15000);
    }
    load().catch(failed);
    return dispose;
  },[current,at,left,top,right,bottom,requestJSON,requestFile]);
  const items=data?.items;
  return <>
    {items?.length?<Viewer key={items[0].src} {...{items,alarm,stamp,close}}
      failed={()=>show({failed:true})}/>:<div className="ivh-head">
      <h3>往日对照</h3>
      <button type="button" onClick={close}>关闭对照</button>
    </div>}
    {!data?<p role="status">正在读取画面…</p>:data.changed?
      <p role="alert">对照记录已变化 <button type="button" onClick={again}>重新查看</button></p>:data.failed?
      <p role="alert">无法读取对照画面 <button type="button" onClick={again}>重试</button></p>:
      !items?.length&&<p role="status">未找到可对照的往日画面</p>}
    {data?.limited&&<small>仅核对了部分往日记录</small>}
  </>;
}

function HistoryButton({disabled,...props}){
  const modal=useRef(null);
  const [open,toggle]=useState(false),[attempt,refresh]=useState(0);
  useEffect(()=>{
    if(!open)return;
    const close=()=>modal.current?.close();
    const hide=()=>{if(document.hidden)close();};
    document.addEventListener('visibilitychange',hide);
    window.addEventListener('pagehide',close);
    return ()=>{
      document.removeEventListener('visibilitychange',hide);
      window.removeEventListener('pagehide',close);
    };
  },[open]);
  if(!validBox(props.box)||!Number.isFinite(Date.parse(props.at)))return null;
  return <>
    <button type="button" disabled={disabled} aria-haspopup="dialog"
      onClick={()=>{toggle(true);modal.current.showModal();}}>往日对照</button>
    <dialog ref={modal} className="ivh-dialog" aria-label="往日对照" onCancel={e=>e.stopPropagation()}
      onClose={e=>{if(!e.currentTarget.open)toggle(false);}}>
      {open&&<Comparison key={attempt} {...props} close={()=>modal.current.close()}
        again={()=>refresh(n=>n+1)}/>}
    </dialog>
  </>;
}

export default function HintHistory({frame,url,...props}){
  return <HistoryButton current={url+'/hint/'+encodeURIComponent(frame.id)}
    at={frame.at} box={frame.review_cue} {...props}/>;
}

export function AlarmHistory({current,at,box,...props}){
  return <div className="ivh-alarm">
    <HistoryButton key={[current,at,...box].join(':')} alarm {...{current,at,box}} {...props}/>
  </div>;
}
