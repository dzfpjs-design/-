import React,{useState,useEffect,useRef} from 'react';
import './industry-smoke-focus.css';

function crop([l,t,r,b],zoom){
  const k=zoom?Math.max(1,Math.min(8,.6/Math.max(r-l,b-t))):1;
  const offset=mid=>Math.max(1-k,Math.min(0,.5-mid*k));
  return {k,x:offset((l+r)/2),y:offset((t+b)/2)};
}

function Detail({src,label,box,view,marked,onError}){
  const [l,t,r,b]=box;
  const {x,y,k}=view;
  const pct=n=>n*100+'%';
  return <div className="iv-focus">
    <img src={src} alt={label+'大图'} onError={onError} draggable={false}
      style={{transform:'translate('+pct(x)+','+pct(y)+') scale('+k+')'}}/>
    {marked&&<div className="iv-focus-box" aria-hidden="true" style={{
      left:pct(x+k*l),top:pct(y+k*t),width:pct(k*(r-l)),height:pct(k*(b-t))
    }}/>}
  </div>;
}

function Tools({zoom,marked,show,mark,area}){
  return <div className="iv-focus-controls">
    {crop(area,true).k>1&&<button type="button" aria-pressed={zoom} onClick={()=>show(!zoom)}>
      {zoom?'恢复全图':'放大疑点'}</button>}
    <button type="button" aria-pressed={marked} onClick={()=>mark(!marked)}>
      {marked?'隐藏标记':'显示标记'}</button>
  </div>;
}

export function WatchFocus({src,label,box}){
  const [zoom,show]=useState(false),[marked,mark]=useState(true);
  return <>
    <Tools {...{zoom,marked,show,mark}} area={box}/>
    <Detail {...{src,label,box,marked}} view={crop(box,zoom)}/>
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
