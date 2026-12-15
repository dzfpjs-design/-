import React, {useEffect, useRef, useState} from 'react';

const dayString = d => d.toISOString().slice(0,10);
const lastQuarter = () => {
  const t=new Date();
  return dayString(new Date(Date.UTC(t.getUTCFullYear(),3*Math.floor(t.getUTCMonth()/3),0)));
};
const quality = value => (value||'').split(',').map(key=>({
  possible_low_illumination:'画面偏暗',possible_high_illumination:'画面过亮',
  possible_low_contrast:'对比度偏低',unverified:'画面质量未核实'
})[key]).filter(Boolean).join(' · ');
const supported = ['nps_redwood', 'nasa_modis'];
const displayTime = value => value && Number.isFinite(Date.parse(value)) ?
  new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}) : '未知';

function Preview({entry,path,requestFile}){
  const [frame,setFrame]=useState(null),[error,setError]=useState(''),[attempt,retry]=useState(0);
  const [recent]=useState(()=>dayString(new Date(Date.now()-2*86400000)));
  const [day,setDay]=useState(recent),[expanded,expand]=useState(false);
  const [archive,setArchive]=useState(false),allowArchive=useRef(true);
  const chooseDay=value=>{allowArchive.current=false;setArchive(false);setDay(value);};
  const satellite=entry.kind==='satellite';
  useEffect(()=>{
    let objectURL;
    const controller=new AbortController();
    const load=async()=>{
      if(satellite&&!day){setFrame(null);setError('请选择影像日期。');return;}
      setFrame(null);setError('');
      try{
        const response=await requestFile(path+'/'+entry.source_id+'/preview.jpg'+(satellite&&day?'?date='+day:''),
          {signal:controller.signal,cache:'no-store'});
        const file=await response.blob();
        if(controller.signal.aborted)return;
        if(file.type!=='image/jpeg')throw Error('来源没有返回可显示的图片。');
        const get=header=>response.headers.get(header);
        objectURL=URL.createObjectURL(file);
        setFrame({url:objectURL,warning:quality(get('X-Reference-Quality')),retrieved:displayTime(get('X-Reference-Retrieved-At')),
          modified:displayTime(get('X-Source-Last-Modified')),actual:get('X-Image-Date-UTC'),requested:get('X-Requested-Date-UTC')});
      }catch(e){
        if(controller.signal.aborted)return;
        // Only recover from an upstream image failure on initial open. Never
        // change a chosen date or substitute another source on access errors.
        if(satellite&&allowArchive.current&&e.status===502&&day!==lastQuarter()){
          allowArchive.current=false;setArchive(true);setDay(lastQuarter());return;
        }
        setError(e.message||'暂时无法读取画面。');
      }
    };
    load();
    return ()=>{controller.abort();if(objectURL)URL.revokeObjectURL(objectURL);};
  },[entry.source_id,entry.version,satellite,path,requestFile,day,attempt]);
  return <div className="ia-reference-preview">
    {satellite&&<label>漳州区域 · 影像日期（UTC）<input type="date" value={day}
      max={new Date().toISOString().slice(0,10)} min="2000-01-01" onChange={e=>chooseDay(e.target.value)}/></label>}
    {archive&&<div className="ia-bar"><strong>历史影像 · {day}</strong>
      <button onClick={()=>chooseDay(recent)}>重试近期影像</button></div>}
    {error?<div role="alert">{error}
      {satellite&&<><small>可更换日期再试。</small>{day!==lastQuarter()&&<button onClick={()=>chooseDay(lastQuarter())}>查看上季末影像 · {lastQuarter()}</button>}</>}
    </div>:!frame?<p role="status">正在读取画面…</p>:<>
      <button className={'ia-frame'+(expanded?' is-large':'')} onClick={()=>expand(!expanded)}
        aria-label={expanded?'缩小画面':'放大画面'} aria-pressed={expanded}>
        <img alt={entry.name} src={frame.url} onError={()=>setError('无法显示图片，请重新读取。')}/>
      </button>
      {frame.warning&&<small className="ia-quality">{frame.warning}</small>}
      <small>{satellite?'影像日期（UTC） '+(frame.actual?.slice(0,10)||'来源未标明'):
        '拍摄时间未知 · 文件更新 '+frame.modified}</small>
      <small>读取于 {frame.retrieved}（北京时间）</small>
    </>}
    <button onClick={()=>retry(attempt+1)}>{error?'重试读取':'刷新画面'}</button>
  </div>;
}

function Sources({app,account,requestJSON,requestFile,onClose}){
  const modal=useRef(null),path='/industry-apps/'+app.id+'/references';
  const [rows,setRows]=useState(null),[error,setError]=useState(''),[reload,refresh]=useState(0);
  const [opened,show]=useState([]),[busy,setBusy]=useState(false),[notice,say]=useState('');
  const admin=account.role==='admin';
  const [manage,setManage]=useState(false);
  const visible=rows?.filter(row=>manage||row.bound);
  useEffect(()=>{
    const dialog=modal.current;dialog.showModal();return ()=>dialog.close();
  },[]);
  useEffect(()=>{
    const ctrl=new AbortController();
    const get=url=>requestJSON(url,{cache:'no-store',signal:ctrl.signal});
    setRows(null);setError('');
    Promise.all([get(path),admin?get('/public-observations/templates'):[]]).then(([entries,templates])=>{
      if(ctrl.signal.aborted)return;
      setRows([...entries,...templates.filter(t=>supported.includes(t.provider_id)&&!entries.some(r=>r.provider_id===t.provider_id))]);
    }).catch(e=>{if(!ctrl.signal.aborted)setError(e.message||'暂时无法读取公开来源。');});
    return ()=>ctrl.abort();
  },[path,admin,reload,requestJSON]);
  async function change(row){
    if(busy)return;
    setBusy(true);say('');setError('');show([]);
    const post=(url,body,method='POST')=>requestJSON(url,{method,body:JSON.stringify(body)});
    try{
      if(!row.source_id){
        const registered=await post('/public-observations/registrations',{provider_id:row.provider_id,confirm_read_only:true});
        if(registered.status!=='published')await post('/public-observations/'+registered.source_id+'/publish',
          {version:registered.version,confirm_read_only:true});
        say('已添加至本工作区。启用后，此应用的成员可以查看画面。');
      }else{
        await post(path+'/'+row.source_id,{version:row.version,bound:!row.bound},'PUT');
        say(row.bound?'已停用，后续无法再读取该画面。':'已启用，可查看画面。');
      }
      refresh(n=>n+1);
    }catch(e){setError(e.message||'请重新核对来源状态。');}
    finally{setBusy(false);}
  }
  return <dialog className="ia-references" ref={modal} aria-label="公开画面" onCancel={e=>{e.preventDefault();onClose();}}>
    <div className="ia-bar"><h2>公开画面</h2><div className="ia-actions">
      {admin&&<button disabled={busy} onClick={()=>setManage(!manage)}>{manage?'完成':'管理来源'}</button>}
      <button onClick={onClose}>关闭</button></div></div>
    {notice&&<p role="status">{notice}</p>}
    {error&&<div role="alert">{error}<button onClick={()=>refresh(n=>n+1)}>重新核对</button></div>}
    {!rows&&!error&&<p role="status">正在读取来源…</p>}
    {visible&&!visible.length&&<p>暂无可查看的画面</p>}
    <div className="ia-reference-grid">{visible?.map(row=>{
      const open=opened.includes(row.source_id);
      return <article key={row.provider_id} className="ia-card">
        <h3>{row.name}</h3>
        <small>{row.provider} · {row.kind==='satellite'?'漳州区域 · 日合成':row.location+' · 静态帧'}</small>
        <div className="ia-actions">
          {row.bound&&row.available&&<button className="ia-primary" disabled={busy} onClick={()=>{say('');show(open?
            opened.filter(id=>id!==row.source_id):[...opened,row.source_id]);}}>{open?'收起画面':'查看画面'}</button>}
          {row.bound&&!row.available&&<small>来源已失效</small>}
          {admin&&manage&&<button disabled={busy} onClick={()=>change(row)}>{!row.source_id?'添加来源':row.bound?'停用':'在此应用启用'}</button>}
        </div>
        {open&&row.bound&&row.available&&<Preview entry={row} {...{path,requestFile}}/>}
      </article>;
    })}</div>
    {busy&&<p role="status">正在保存…</p>}
  </dialog>;
}

export default function References(props){
  const [active,setActive]=useState(false);
  return <><button type="button" disabled={props.locked} onClick={()=>setActive(true)}>公开画面</button>
    {active&&<Sources {...props} onClose={()=>setActive(false)}/>}</>;
}
