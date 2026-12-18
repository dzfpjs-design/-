import React,{useCallback,useEffect,useMemo,useRef} from 'react';

// A card may also be pinned in a map dialog. Share in-flight and successful
// receipts, but never let a failed receipt interrupt the duty officer's work.
export function useDisplayReceipt(path,requestJSON,failed){
  const sent=useMemo(()=>new Map(),[path]);
  const show=useCallback(async item=>{
    const key=item.id+':'+item.version, prior=sent.get(key);
    if(prior&&prior.after>Date.now())return;
    const state={after:Infinity,delay:Math.min(30000,(prior?.delay||1500)*2)};
    sent.set(key,state);
    if(sent.size>128)sent.delete(sent.keys().next().value);
    const controller=new AbortController();
    let timer;
    try{
      const timeout=new Promise((_,reject)=>{
        timer=window.setTimeout(()=>{reject(Error());controller.abort();},8000);
      });
      const result=await Promise.race([timeout,requestJSON(path+'/alerts/shown',{
        method:'POST',signal:controller.signal,body:JSON.stringify({task_id:item.id,display_token:item.display_token})
      })]);
      if(!result?.ok)throw Error();
    }catch{
      // A later successful poll supplies a fresh token and visibility check.
      state.after=Date.now()+state.delay;
    }finally{
      window.clearTimeout(timer);
    }
  },[path,requestJSON,sent]);
  return failed?null:show;
}

export function AlertTitle({as:Tag,item,show,children}){
  const ref=useRef(null);
  useEffect(()=>{
    const node=ref.current;
    if(!item?.display_token||!show||!window.IntersectionObserver)return;
    let disposed=false;
    const observer=new IntersectionObserver(([entry])=>{
      if(disposed||document.visibilityState!=='visible'||!node.isConnected||
        !entry.isIntersecting||entry.intersectionRatio<.5)return;
      if(node.checkVisibility&&!node.checkVisibility({opacityProperty:true,visibilityProperty:true}))return;
      // Intersection alone also counts a card behind an open dialog.
      const {left,top,width,height}=entry.intersectionRect;
      if(width>0&&height>0&&node.contains(document.elementFromPoint(left+width/2,top+height/2)))show(item);
    },{threshold:.5});
    const observe=()=>{
      observer.disconnect();
      if(document.visibilityState==='visible')observer.observe(node);
    };
    observe();
    document.addEventListener('visibilitychange',observe);
    return ()=>{
      disposed=true;
      document.removeEventListener('visibilitychange',observe);
      observer.disconnect();
    };
  },[item,show]);
  return <Tag ref={ref}>{children}</Tag>;
}
