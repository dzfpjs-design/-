import React,{useEffect,useRef,useState} from 'react';

// The key is held only in memory. Each claim/version needs fresh server authorisation.
function cache(name,value){
  return new Promise((resolve,reject)=>{
    const open=indexedDB.open('field-notes',1);
    open.onupgradeneeded=()=>open.result.createObjectStore('drafts').createIndex('expires','expires');
    open.onerror=open.onblocked=()=>reject(Error());
    open.onsuccess=()=>{
      const db=open.result,tx=db.transaction('drafts','readwrite'),store=tx.objectStore('drafts');
      const expired=store.index('expires').openCursor(IDBKeyRange.upperBound(Date.now()));
      expired.onsuccess=()=>{const row=expired.result;if(row){row.delete();row.continue();}};
      const req=value===undefined?store.get(name):value===null?store.delete(name):store.put(value,name);
      tx.oncomplete=()=>{db.close();resolve(req.result);};
      tx.onabort=()=>{db.close();reject(Error());};
    };
  });
}

const writes=new Map();
function serialize(key,fn){
  const job=(writes.get(key)||Promise.resolve()).catch(()=>{}).then(fn);
  writes.set(key,job);
  const done=()=>{if(writes.get(key)===job)writes.delete(key);};
  job.then(done,done);
  return job;
}
export function discardDraft(key){
  if(typeof indexedDB!=='undefined')serialize(key,()=>cache(key,null)).catch(()=>{});
}
const code=new TextEncoder();
async function pack(key,id,draft,file){
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const meta=code.encode(JSON.stringify({draft,file:file&&{name:file.name,type:file.type}}));
  const bytes=await new Blob(file?[meta,file]:[meta]).arrayBuffer();
  const body=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:code.encode(id)},key,bytes);
  return {body,iv,size:meta.byteLength,expires:Date.now()+7*86400000};
}
async function unpack(key,id,entry){
  const bytes=await crypto.subtle.decrypt({name:'AES-GCM',iv:entry.iv,additionalData:code.encode(id)},key,entry.body);
  const {draft,file}=JSON.parse(new TextDecoder().decode(bytes.slice(0,entry.size)));
  return {draft,file:file&&new File([bytes.slice(entry.size)],file.name,{type:file.type})};
}

export function useLocalDraft({task,id,base,requestJSON,draft,setDraft}){
  const [state,status]=useState(task.draft_cache?'loading':''),[round,retry]=useState(0),[photo,show]=useState(null);
  const secret=useRef(),last=useRef(0),touched=useRef(false);
  const enabled=!!task.draft_cache;
  useEffect(()=>{
    if(!enabled)return;
    const control=new AbortController();
    let active=true;
    (async()=>{
      const res=await requestJSON(base+'/draft-access',{method:'POST',signal:control.signal,body:JSON.stringify({version:task.version})});
      const key=await crypto.subtle.importKey('raw',Uint8Array.from(atob(res.key),c=>c.charCodeAt(0)),'AES-GCM',false,['encrypt','decrypt']);
      const entry=await serialize(id,()=>cache(id));
      if(!active)return;
      if(entry&&entry.expires>Date.now()){
        const copy=await unpack(key,id,entry);
        if(!active)return;
        if(touched.current){status('conflict');return;}
        setDraft(copy.draft);show(copy.file);status('restored');
      }else status('ready');
      secret.current=key;
      if(touched.current)save(draft,photo);
    })().catch(()=>{if(active)status('error');});
    return ()=>{active=false;control.abort();};
  },[enabled,id,round]);
  function save(next,file=photo){
    if(!enabled)return;
    touched.current=true;
    const secretKey=secret.current;
    if(!secretKey)return;
    const token=++last.current;
    status('writing');
    serialize(id,async()=>{
      if(last.current!==token)return;
      await cache(id,await pack(secretKey,id,next,file));
    }).then(()=>{if(last.current===token)status('saved');},()=>{if(last.current===token)status('error');});
  }
  const keep=(file,next=draft)=>{show(file);save(next,file);};
  const writing=state==='loading'||state==='writing';
  const hint={loading:'正在核对本机草稿…',writing:'正在暂存…',restored:'已恢复本机草稿，请核对后保存。',saved:'已暂存本机，7 天内可恢复。',
    conflict:'另有未恢复的草稿，已保留当前输入。请先在线保存。',error:'无法读取或暂存本机草稿，请保留页面并在线保存。'}[state];
  function info(locked,upload){
    if(!enabled||(!hint&&!photo))return null;
    return <div className="fx-reminder">
      <small role="status">{hint}</small>
      {state==='error'&&<button disabled={locked} onClick={()=>{status('loading');retry(n=>n+1);}}>重试暂存</button>}
      {photo&&<div><b>照片待补交 · {photo.name}</b>　<button disabled={locked||writing} onClick={()=>upload(photo)}>补交照片</button>
        <button disabled={locked||writing} onClick={()=>keep(null)}>移除待交照片</button></div>}
    </div>;
  }
  return {info,photo,save,keep,loading:state==='loading',writing};
}
