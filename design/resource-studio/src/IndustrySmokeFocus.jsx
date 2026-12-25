import React,{useState,useEffect,useRef} from 'react';
import {viewport} from './industry-review-viewport.mjs';
import './industry-smoke-focus.css';

const full=viewport(1,0,0);
const maxScale=8;

export function crop([l,t,r,b],zoom){
  if(!zoom)return full;
  const k=Math.max(1,Math.min(maxScale,.6/Math.max(r-l,b-t)));
  return viewport(k,.5-(l+r)*k/2,.5-(t+b)*k/2);
}

function Detail({src,label,box,view,marked,onError,controls}){
  const [l,t,r,b]=box||[];
  const {x,y,scale:k}=view;
  const pct=n=>n*100+'%';
  return <div className="iv-focus" {...controls}>
    <img src={src} alt={label+'大图'} onError={onError} draggable={false}
      style={{transform:'translate('+pct(x)+','+pct(y)+') scale('+k+')'}}/>
    {box&&marked&&<div className="iv-focus-box" aria-hidden="true" style={{
      left:pct(x+k*l),top:pct(y+k*t),width:pct(k*(r-l)),height:pct(k*(b-t))
    }}/>}
  </div>;
}

function Tools({zoom,marked,show,mark,area}){
  return <div className="iv-focus-controls">
    {crop(area,true).scale>1&&<button type="button" aria-pressed={zoom} onClick={()=>show(!zoom)}>
      {zoom?'恢复全图':'放大疑点'}</button>}
    <button type="button" aria-pressed={marked} onClick={()=>mark(!marked)}>
      {marked?'隐藏标记':'显示标记'}</button>
  </div>;
}

export function WatchFocus({src,label,box,caption,onError}){
  const [view,move]=useState(full),[marked,mark]=useState(true);
  const drag=useRef(null);
  const {scale,x,y}=view;
  const target=box&&crop(box,true);
  function zoom(next,u=.5,v=.5){
    const k=Math.max(1,Math.min(maxScale,next));
    move(viewport(k,.5-(u-x)*k/scale,.5-(v-y)*k/scale));
  }
  function start(e){
    if(drag.current||!e.isPrimary||e.button!==0)return;
    const rect=e.currentTarget.getBoundingClientRect();
    if(!rect.width||!rect.height)return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current={id:e.pointerId,left:e.clientX,top:e.clientY,rect,view};
  }
  function pan(e){
    const d=drag.current;
    if(d?.id!==e.pointerId)return;
    const dx=e.clientX-d.left,dy=e.clientY-d.top;
    if(!d.moved&&Math.hypot(dx,dy)<4)return;
    d.moved=true;
    if(d.view.scale>1)move(viewport(d.view.scale,d.view.x+dx/d.rect.width,d.view.y+dy/d.rect.height));
  }
  function finish(e){
    const d=drag.current;
    if(d?.id!==e.pointerId)return;
    if(e.type==='pointerup'){
      pan(e);
      if(!d.moved&&scale<maxScale){
        zoom(scale*2,(d.left-d.rect.left)/d.rect.width,(d.top-d.rect.top)/d.rect.height);
      }
    }
    drag.current=null;
  }
  function key(e){
    if(e.ctrlKey||e.metaKey||e.altKey)return;
    const delta={ArrowLeft:[1,0],ArrowRight:[-1,0],ArrowUp:[0,1],ArrowDown:[0,-1]}[e.key];
    if(delta&&scale>1)move(viewport(scale,x+delta[0]/5,y+delta[1]/5));
    else if(e.key==='+'||e.key==='=')zoom(scale*2);
    else if(e.key==='-')zoom(scale/2);
    else if(e.key==='Home')move(full);
    else return;
    e.preventDefault();
  }
  return <>
    <div className="iv-watch-tools" role="group" aria-label="查看画面">
      <div className="iv-watch-scale">
        <button type="button" aria-label="缩小画面" disabled={scale===1} onClick={()=>zoom(scale/2)}>−</button>
        <output>{+scale.toFixed(1)}×</output>
        <button type="button" aria-label="放大画面" disabled={scale===maxScale} onClick={()=>zoom(scale*2)}>＋</button>
      </div>
      <button type="button" disabled={scale===1} onClick={()=>move(full)}>恢复全图</button>
      {box&&<div className="iv-watch-marks">
        {target?.scale>1&&<button type="button" onClick={()=>move(target)}>放大疑点</button>}
        <button type="button" aria-pressed={marked} onClick={()=>mark(!marked)}>
          {marked?'隐藏标记':'显示标记'}</button>
      </div>}
    </div>
    <Detail {...{src,label,box,view,marked,onError}} controls={{
      tabIndex:0,role:'group','aria-label':label+'缩放区域','data-scale':scale,
      onPointerDown:start,onPointerMove:pan,onPointerUp:finish,onPointerCancel:finish,
      onLostPointerCapture:finish,onKeyDown:key
    }}/>
    <small className="iv-watch-caption">{caption}</small>
  </>;
}

function Pair({frame,url,requestFile,stamp}){
  const prior=frame.comparison;
  const [pictures,setPictures]=useState(null),[failed,fail]=useState(false),[attempt,retry]=useState(0);
  const [zoom,show]=useState(false),[marked,mark]=useState(true);
  const area=prior.box.map((v,i)=>i<2?Math.min(v,prior.current[i]):Math.max(v,prior.current[i]));
  const view=crop(area,zoom);
  useEffect(()=>{
    let open=true;
    const controller=new AbortController(), urls=[];
    setPictures(null);fail(false);
    Promise.all([prior.id,frame.id].map(async id=>{
      const response=await requestFile(url+'/hint/'+id,{signal:controller.signal,cache:'no-store'});
      if(!response.ok)throw Error();
      return response.blob();
    })).then(blobs=>{
      if(!open)return;
      for(const blob of blobs)urls.push(URL.createObjectURL(blob));
      setPictures(urls);
    }).catch(()=>{if(open)fail(true);});
    return ()=>{open=false;controller.abort();urls.forEach(src=>URL.revokeObjectURL(src));};
  },[url,requestFile,prior.id,frame.id,attempt]);
  if(failed)return <div role="alert">无法读取对比画面。 <button type="button"
    onClick={()=>retry(n=>n+1)}>重新读取</button></div>;
  if(!pictures)return <p role="status">正在读取画面…</p>;
  return <>
    <Tools {...{zoom,marked,show,mark,area}}/>
    <div className="iv-pair">
      {[prior,frame].map((photo,i)=><figure key={photo.id}>
        <figcaption>{i?'当前':'此前'}　<time dateTime={photo.at}>{stamp(photo.at)}</time></figcaption>
        <Detail src={pictures[i]} label={i?'当前画面':'此前画面'} box={i?prior.current:prior.box}
          view={view} marked={marked} onError={()=>fail(true)}/>
      </figure>)}
    </div>
  </>;
}

export function CompareHints({frame,url,requestFile,stamp,locked}){
  const modal=useRef(null);
  const [open,toggle]=useState(false);
  return <div>
    <button type="button" disabled={locked} onClick={()=>{toggle(true);modal.current.showModal();}}>前后对比</button>
    <dialog ref={modal} className="iv-pair-dialog" aria-label="前后画面对比"
      onCancel={e=>e.stopPropagation()} onClose={e=>{if(!e.currentTarget.open)toggle(false);}}>
      <button type="button" onClick={()=>modal.current.close()}>关闭对比</button>
      {open&&<Pair {...{frame,url,requestFile,stamp}}/>}
    </dialog>
  </div>;
}
