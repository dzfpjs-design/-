import React,{useEffect,useRef,useState} from 'react';
import './industry-risk.css';

const tabs=['分区预判','道路与路线','已派巡护'];
const windowOf=n=>({start:'',end:'',forecasts:Array.from({length:n},()=>({}))});
const fresh=()=>({zones:[{}],windows:[windowOf(1)],dwell:10,roads:[]});
const span=r=>r.start.replace('T',' ')+' 至 '+r.end.replace('T',' ');
const rows=['湿度 (%)','风速 (米/秒)','降水 (毫米)'];


function Field({name,value,edit,choices,type='text',...props}){
  return <label>{name}
    {choices?<select value={value||'unknown'} onChange={e=>edit(e.target.value)}>
      <option value="unknown">待核实</option><option value="yes">{choices[0]}</option>
      <option value="no">{choices[1]}</option>
    </select>:<input type={type} value={value??''} {...props} onChange={e=>edit(type==='number'?
      e.target.value===''?null:e.target.valueAsNumber:e.target.value)}/>}
  </label>;
}

export default function IndustryRisk({app,path,requestJSON,onClose,open}){
  const ref=useRef(),attempt=useRef(),body=useRef(),[data,setData]=useState(null),[plan,setPlan]=useState(fresh);
  const [tab,setTab]=useState(0),[idx,setIdx]=useState(0),[busy,setBusy]=useState(true);
  const [dirty,setDirty]=useState(false),[warn,setWarn]=useState(''),[status,setStatus]=useState('');
  const [issuing,setIssuing]=useState(false),[discard,setDiscard]=useState(false);
  const url=path+'/risk',current=data?.current,canEdit=data?.can_edit;
  function show(next){setTab(next);setIssuing(false);setDiscard(false);if(body.current)body.current.scrollTop=0;}
  async function load(message=''){
    setBusy(true);setWarn('');setStatus('');
    try{
      const saved=await requestJSON(url,{cache:'no-store'});
      if(saved.release_id!==app.release_id)throw Error('业务已更新，请重新打开工作台。');
      const next=saved.current?.plan||fresh();
      if(!saved.current&&saved.subjects?.length){
        next.zones=saved.subjects.slice(0,8).map(name=>({name}));
        next.windows=[windowOf(next.zones.length)];
      }
      setData(saved);setPlan(next);setDirty(false);setDiscard(false);
      setIdx(i=>Math.min(i,(saved.current?.plan.windows.length||1)-1));
      setStatus(saved.stale?'监测或巡护反馈有更新，请重新生成建议。':message);
    }catch(e){setWarn(e.message||'未能读取巡护安排。');}
    finally{setBusy(false);}
  }
  useEffect(()=>{
    const dlg=ref.current;dlg.showModal();load();
    return ()=>dlg.close();
  },[url]);
  function change(run){
    const copy=structuredClone(plan);run(copy);setPlan(copy);
    setDirty(true);setWarn('');setStatus('');setIssuing(false);setDiscard(false);
  }
  function field(name,access,key,opts={}){
    return <Field {...{name,...opts}} value={access(plan)[key]} edit={v=>change(p=>{access(p)[key]=v;})}/>;
  }
  function submit(kind){
    return async e=>{
      e?.preventDefault();if(busy||!canEdit)return;
      const confirm=kind==='issue';
      const payload={previous:current?.id||null,release_id:app.release_id,...(confirm?
        {accept:true,index:idx,recipient:data.recipient}:{plan,prepare:kind==='prepare'})};
      const signature=JSON.stringify(payload);
      if(attempt.current?.signature!==signature)attempt.current={signature,id:crypto.randomUUID()};
      setBusy(true);setWarn('');setStatus('');
      try{
        await requestJSON(url+(confirm?'/confirm':''),{method:'POST',body:JSON.stringify({...payload,request_id:attempt.current.id})});
        attempt.current=null;
        setDirty(false);
        show(confirm?2:kind==='prepare'?1:tab);
        await load(confirm?'巡护任务已派发':kind==='prepare'?'已更新巡护安排':'草稿已保存');
      }catch(e){setWarn(e.message||'未能保存，请重试。');setBusy(false);}
    };
  }
  const win=plan.windows[idx],result=!dirty&&current?.results[idx];
  const assigned=result&&data.history.find(h=>h.start<result.end&&h.end>result.start);
  function close(){if(!busy)dirty?setDiscard(true):onClose();}
  return <dialog ref={ref} className="ir-planner" aria-label="火险巡护" onCancel={e=>{e.preventDefault();close();}}>
    <div className="ir-top"><h2>火险巡护</h2>
      <button disabled={busy} onClick={close}>关闭</button></div>
    <nav aria-label="巡护安排">{tabs.map((title,i)=>
      <button key={title} disabled={busy} aria-pressed={tab===i} onClick={()=>show(i)}>{title}</button>)}</nav>
    <div ref={body} className="ir-body">
    {data&&tab===2&&(!data.history.length?<p>暂无巡护任务</p>:data.history.map(record=>
      <article key={record.task_id}><strong>{span(record)} · {record.minutes} 分钟</strong>
        <p>{record.stops.join('、')} · {record.state} {record.outcome}</p>
        <button onClick={()=>dirty?setDiscard(true):open(record.task_id)}>查看任务</button></article>))}
    {data&&tab!==2&&<>
      {!canEdit&&<small>由防火值班负责人安排巡护</small>}
      <fieldset disabled={busy||!canEdit}>
        {tab===0&&<>
          <div className="ir-line">
            {field('预报来源',p=>p,'source',{maxLength:100})}
            {field('发布时间',p=>p,'issued',{type:'datetime-local'})}
            {field('高火险期',p=>p,'season',{choices:['是','否']})}
          </div>
          <h3>巡护分区</h3>
          <datalist id="ir-subjects">{data.subjects?.map(s=><option key={s} value={s}/>)}</datalist>
          {plan.zones.map((z,i)=>{
            const access=p=>p.zones[i];
            return <div className="ir-line" key={i}>
              {field('地块或巡护点',access,'name',{maxLength:40,list:'ir-subjects'})}
              {field('植被',access,'vegetation',{choices:['偏干','未见偏干']})}
              {field('地形',access,'exposed',{choices:['山脊或风口','其他']})}
              {field('历史火情',access,'history',{choices:['有记录','未查见']})}
              {field('视频关注点',access,'camera',{maxLength:40})}
              {plan.zones.length>1&&<button onClick={()=>change(p=>{p.zones.splice(i,1);p.windows.forEach(w=>w.forecasts.splice(i,1));})}>移除</button>}
            </div>;
          })}
          {plan.zones.length<8&&<button onClick={()=>change(p=>{p.zones.push({});p.windows.forEach(w=>w.forecasts.push({}));})}>＋ 添加分区</button>}
          <h3>分时预报</h3>
        </>}
        </fieldset>
        <div className="ir-line">
          {plan.windows.map((w,i)=><button onClick={()=>{setIdx(i);setIssuing(false);}} aria-pressed={idx===i} key={i}>
            {w.start?w.start.slice(5).replace('T',' '):'时段 '+(i+1)}</button>)}
          {canEdit&&tab===0&&plan.windows.length<6&&<button onClick={()=>{setIdx(plan.windows.length);change(p=>p.windows.push(windowOf(p.zones.length)));}}>＋ 添加时段</button>}
        </div>
        <fieldset disabled={busy||!canEdit}>
        {tab===0?<><div className="ir-line">
          {field('开始',p=>p.windows[idx],'start',{type:'datetime-local'})}
          {field('结束',p=>p.windows[idx],'end',{type:'datetime-local'})}
          {plan.windows.length>1&&<button onClick={()=>{change(p=>p.windows.splice(idx,1));setIdx(0);}}>移除此时段</button>}
        </div>
        {win.forecasts.map((f,i)=>{
          const access=p=>p.windows[idx].forecasts[i];
          return <div className="ir-line" key={i}><b>{plan.zones[i].name||'分区 '+(i+1)}</b>
            {['humidity','wind','rain'].map((key,k)=><React.Fragment key={key}>
              {field(rows[k],access,key,{type:'number',min:0,max:[100,150,3000][k],step:'any'})}
            </React.Fragment>)}
            {field('高火险预警',access,'warning',{choices:['已有预警','暂无预警']})}
          </div>;
        })}</>:<>
          {result&&<article className="ir-result">
            <strong>{span(result)}</strong>
            <h3>{result.path.join(' → ')||'暂无可行路线'}</h3>
            {result.minutes>0&&<p>往返约 {result.minutes} 分钟 · 停留检查 {result.stops.join('、')}</p>}
            {result.places.map(z=><div className="ir-place" key={z.name}>
              <b>{z.name} · {z.level}</b>　{z.frequency}　{z.omitted&&<em>未覆盖 · {z.omitted}</em>}
              <small>{[...z.reasons,z.missing.length?'待核对'+z.missing.join('、'):'',z.camera?'视频 · '+z.camera:'检查视频覆盖'].filter(Boolean).join('，')}</small>
            </div>)}
          </article>}
          <h3>双向道路</h3>
          <div className="ir-line">
            {field('出发点',p=>p,'origin',{maxLength:40})}
            {field('每处停留 (分钟)',p=>p,'dwell',{type:'number',min:1,max:180})}
          </div>
          <datalist id="ir-places">{[...new Set([plan.origin,...plan.zones.map(z=>z.name),...plan.roads.flatMap(r=>[r.a,r.b])].filter(Boolean))].map(s=><option key={s} value={s}/>)}</datalist>
          {plan.roads.map((road,i)=>{
            const access=p=>p.roads[i],opts={maxLength:40,list:'ir-places'};
            return <div className="ir-line" key={i}>
              {field('起点',access,'a',opts)}{field('终点',access,'b',opts)}
              {field('单程 (分钟)',access,'minutes',{type:'number',min:1,max:1440,disabled:!!road.blocked})}
              <label className="ir-block"><input type="checkbox" checked={!!road.blocked}
                onChange={e=>change(p=>{p.roads[i].blocked=e.target.checked;})}/>封路</label>
              <button onClick={()=>change(p=>p.roads.splice(i,1))}>移除</button>
            </div>;
          })}
          {plan.roads.length<48&&<button onClick={()=>change(p=>p.roads.push({a:p.origin||'',b:p.zones.find(z=>!p.roads.some(r=>r.b===z.name))?.name||''}))}>＋ 添加道路</button>}
        </>}
      </fieldset>
    </>}
    </div>
    {busy&&<p role="status">正在处理…</p>}
    {warn&&<div className="ir-notice" role="alert">{warn}<button onClick={()=>dirty?setDiscard(true):load()}>重新读取</button></div>}
    {status&&<small role="status">{status}</small>}
    {discard?<div className="ir-actions">有修改尚未保存
      <button onClick={()=>setDiscard(false)}>继续编辑</button><button onClick={onClose}>放弃并关闭</button></div>:
      data&&tab!==2&&canEdit&&<div className="ir-actions">
        {issuing?<><b>将巡护任务交给{data.role}</b>
          <button disabled={busy} onClick={()=>setIssuing(false)}>取消</button>
          <button className="ir-primary" disabled={busy} onClick={submit('issue')}>确认派发巡护</button></>:
          <>
            {dirty&&<button disabled={busy} onClick={submit('save')}>保存草稿</button>}
            {tab===0?<button className="ir-primary" onClick={()=>show(1)}>核对道路</button>:
              !result?<button className="ir-primary" disabled={busy} onClick={submit('prepare')}>生成巡护建议</button>:
              assigned?<button onClick={()=>open(assigned.task_id)}>查看已派任务</button>:
              !data.recipient?<small>尚未配置巡护业务</small>:
              result.stops.length>0&&<button className="ir-primary" disabled={busy} onClick={()=>setIssuing(true)}>安排巡护</button>}
          </>}
      </div>}
  </dialog>;
}
