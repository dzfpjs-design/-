import React,{useEffect,useRef,useState} from 'react';

import IndustryVideo from './IndustryVideo';
import IndustryInfrared from './IndustryInfrared';
import Operations from './IndustryOperations';
import IndustryHandover from './IndustryHandover';
import IndustryAircraftGateway from './IndustryAircraftGateway';
import './industry-camera.css';

const contextTypes={thermal_anomaly:'satellite',fire_weather:'sensor'};
const metrics={thermal_anomaly:'卫星热异常',fire_weather:'火场气象',smoke_detected:'检测到烟雾',smoke_probability:'烟雾概率',smoke_concentration:'烟雾浓度',anomaly:'一般异常'};
const kinds={camera:'摄像头',sensor:'环境传感器',satellite:'遥感影像',field:'现场核查',other:'其他'};
const totals={queued:'等待办理',processed:'已办理步骤',waiting:'待补资料',failed:'办理失败',learned:'关联历史的步骤',automatic_alerts:'自动告警'};
const modelName=name=>name.replace(/^deepseek-v(\d+)-(pro|flash)(?= · |$)/i,
  (_,version,edition)=>'DeepSeek V'+version+' '+(edition.toLowerCase()==='pro'?'Pro':'Flash'));
const dimensions=[['sources','source_id','监测设备'],['extractors','extractor_id','识别能力'],['entities','entity_id','监测对象']];
const numbered=metric=>['smoke_probability','smoke_concentration'].includes(metric);
const sourceName=(rows,id)=>rows.find(r=>r.id===id)?.name||'不可用';
const shortName=name=>name.replace(/\s*[（(]JMA\s*\/\s*NOAA[）)]\s*$/i,'');
const newGrant=()=>({source_id:'',extractor_id:'',entity_id:'',metric:'smoke_detected',
  source:'camera',threshold:'',max_age_seconds:3600,bound:true,version:0});

function Summary({data,save,busy}){
  const [enabled,setEnabled]=useState(data.enabled);
  const [model,setModel]=useState(data.reasoning_model_id||'');
  const models=data.models||[];
  const changed=enabled!==data.enabled||model!==(data.reasoning_model_id||'');
  const missing=model&&!models.some(m=>m.id===model);
  const stale=data.enabled&&data.checked_at&&Date.now()-Date.parse(data.checked_at)>180000;
  return <>
    <dl className="ia-totals">{Object.entries(totals).map(([key,name])=>
      <div key={key}><dt>{name}</dt><dd>{data[key]??'—'}</dd></div>)}</dl>
    {(data.issue||stale)&&<p className="ia-warn" role="alert">{data.issue||'自动办理服务未响应'}</p>}
    <fieldset disabled={busy}>
      <label className="ia-check"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/>自动办理</label>
      <label>业务研判<select aria-label="业务研判" value={model} onChange={e=>setModel(e.target.value)}>
        <option value="">本地业务规则</option>
        {missing&&<option value={model} disabled>原模型不可用</option>}
        {models.map(item=><option key={item.id} value={item.id}>{modelName(item.name)}</option>)}
      </select></label>
      <div className="ia-actions">
        <button className="ia-primary" disabled={!changed||(enabled&&!!missing)} onClick={()=>save({
          enabled,revision:data.revision,...(missing?{}:{reasoning_model_id:model||null})})}>保存设置</button>
      </div>
    </fieldset>
  </>;
}

function usage(data,row){
  const flows=data.businesses||[];
  const options=flows.filter(b=>row.metric==='anomaly'?b.anomaly:b.smoke);
  const fixed=options.length===1&&(flows.length===1||row.metric!=='anomaly');
  const selected=options.filter(b=>fixed||row.business_keys?.includes(b.key));
  return {options,selected,fixed};
}

const sightFields=[
  ['longitude','经度',-180,180,'−180 至 180'],
  ['latitude','纬度',-90,90,'−90 至 90'],
  ['heading','朝向（°）',0,360,'正北 0，正东 90'],
  ['hfov','水平视场角（°）',0,360,'大于 0 至 360'],
  ['range_m','有效距离（米）',0,100000,'大于 0 至 100000']
];
const obstacles={unknown:'待核实',clear:'无遮挡',blocked:'有遮挡'};
function validSight([key,,min,max],value){
  const number=Number(value);
  return value!=null&&value!==''&&Number.isFinite(number)&&
    (key==='hfov'||key==='range_m'?number>min:number>=min)&&(key==='heading'?number<max:number<=max);
}
function savedSight(value,expected){
  if(!expected)return value==null;
  return value?.obstruction===expected.obstruction&&sightFields.every(([key])=>value[key]===expected[key]);
}
const coords=sightFields.slice(0,2);
const pointOK=p=>coords.every(f=>validSight(f,p[f[0]]));
const heatOK=p=>pointOK(p)&&+p.radius_m>=100&&+p.radius_m<=10000;
const repeatedHeat=items=>new Set(items.map(p=>[+p.longitude,+p.latitude].join(','))).size!==items.length;
const pointValues=p=>({longitude:Number(p.longitude),latitude:Number(p.latitude)});
const heatValues=(point,items)=>({...pointValues(point),...(items.length?{
  fixed_sources:items.map(p=>({...pointValues(p),radius_m:Number(p.radius_m)}))}:{})});
function savedHeat(value,expected){
  if(!expected)return value==null;
  const same=(a,b)=>a?.latitude===b.latitude&&a?.longitude===b.longitude;
  const actual=value?.fixed_sources||[], fixed=expected.fixed_sources||[];
  return same(value,expected)&&actual.length===fixed.length&&fixed.every((p,i)=>
    same(actual[i],p)&&actual[i].radius_m===p.radius_m);
}
const reception={waiting:'等待接收',receiving:'正在接收',pending:'等待分析',retry:'等待重试',
  solar:'可能受太阳光干扰，本次影像未采用',
  interrupted:'受卫星运行状态影响，本次影像未采用',
  processed:'已分析',delayed:'接收延迟',blocked:'接收受阻',stopped:'已停止接收',invalid:'请核对接收设置'};
const localTime=value=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',
  month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
function Reception({point,bound,status,name,url,requestJSON,verified}){
  const state=bound?status?.state:'stopped';
  const waiting=state==='waiting'&&!!status.unavailable_slot;
  return <div className="ia-satellite-status" data-state={state}>
    <span>葵花九号 · JMA / NOAA　<b>{waiting?'本次影像暂未收到':reception[state]||'接收状态待更新'}</b></span>
    {pointOK(point)&&<small>经度 {point.longitude}°　纬度 {point.latitude}°
      {!!point.fixed_sources?.length&&'　固定热源 '+point.fixed_sources.length+' 处'}</small>}
    {bound&&status?.unavailable_slot&&<small>{state==='solar'?'受影响时次':'本次影像时间'} {localTime(status.unavailable_slot)}</small>}
    {(status?.observed_at||status?.received_at)&&<small>
      {!['pending','processed'].includes(state)&&'上次'}
      {status.observed_at&&'观测 '+localTime(status.observed_at)+'　'}
      {status.received_at&&'接收 '+localTime(status.received_at)}</small>}
    {bound&&status?.summary&&<small>{status.summary}</small>}
    {bound&&status?.next_attempt&&!['stopped','receiving'].includes(state)&&<small>
      {waiting||['retry','delayed','blocked','invalid'].includes(state)?'下次重试':'下次接收'} {localTime(status.next_attempt)}</small>}
    {verified&&state==='processed'&&status.infrared&&<IndustryInfrared
      key={JSON.stringify([url,status.infrared,status.observed_at,status.received_at,point])}
      path={url+'/himawari/'+encodeURIComponent(status.infrared)+'/images'}
      observedAt={status.observed_at} {...{point,name,requestJSON}}/>}
  </div>;
}
function Coordinates({point,change,prefix=''}){
  return coords.map(([key,label,min,max,hint])=>{
    const wrong=point[key]!==''&&point[key]!=null&&!validSight([key,label,min,max],point[key]);
    return <label key={key}>{label}（°）
      <input type="number" aria-label={prefix+label} min={min} max={max} required step="any"
        placeholder={hint} value={point[key]??''} aria-invalid={wrong}
        onChange={e=>change({...point,[key]:e.target.value})}/>
      {wrong&&<small>请输入 {min} 至 {max} 之间的数值</small>}
    </label>;
  });
}
function ReceptionFields({point,setPoint,items,update}){
  return <>
    <div className="ia-sight-fields"><Coordinates point={point} change={setPoint}/></div>
    <details className="ia-fixed-heat">
      <summary>附近固定热源{items.length?' · '+items.length+' 处':'（选填）'}</summary>
      {items.map((p,i)=>{
        const replace=v=>update(items.map((a,j)=>i===j?v:a));
        const prefix='固定热源 '+(i+1)+' ';
        return <div key={i} className="ia-heat-point">
          <div className="ia-bar"><b>{prefix}</b>
            <button type="button" aria-label={'移除固定热源 '+(i+1)}
              onClick={()=>update(items.filter((_,j)=>i!==j))}>移除</button></div>
          <div className="ia-sight-fields">
            <Coordinates point={p} prefix={prefix} change={replace}/>
            <label>半径（米）<input type="number" min="100" max="10000" step="any" required
              aria-label={prefix+'半径'} placeholder="100 至 10000" value={p.radius_m??''}
              onChange={e=>replace({...p,radius_m:e.target.value})}/></label>
          </div>
        </div>;
      })}
      {items.length<20&&<button type="button" onClick={()=>update([...items,{}])}>添加固定热源</button>}
    </details>
    {items.some(p=>!heatOK(p))?<small className="ia-heat-error">请补全固定热源的坐标和半径，半径为 100 至 10000 米。</small>:
      repeatedHeat(items)&&<small className="ia-heat-error">请移除坐标重复的固定热源。</small>}
  </>;
}
function CameraView({view,update}){
  return <div className="ia-sight-fields">
    {sightFields.map(field=>{
      const [key,label,min,max,hint]=field;
      const invalid=view[key]!==''&&view[key]!=null&&!validSight(field,view[key]);
      return <label key={key}>{label}
        <input type="number" aria-label={label} required min={min} max={max} step="any" placeholder={hint}
          aria-invalid={invalid} value={view[key]??''} onChange={e=>update({...view,[key]:e.target.value,
            ...(['longitude','latitude'].includes(key)?{obstruction:'unknown'}:{})})}/>
        {invalid&&<small>{key==='heading'?'需大于等于 0 且小于 360':hint}</small>}
      </label>;
    })}
    <label>目标方向遮挡
      <select aria-label="目标方向遮挡" value={view.obstruction}
        onChange={e=>update({...view,obstruction:e.target.value})}>
        {Object.entries(obstacles).map(([key,text])=><option key={key} value={key}>{text}</option>)}
      </select>
    </label>
  </div>;
}

function GrantEditor({row,data,busy,save,cancel,automatic=false}){
  const [draft,setDraft]=useState(()=>row.version||!data.businesses||data.businesses.some(b=>b.smoke)?
    row:{...row,metric:'anomaly'});
  const [viewEnabled,setViewEnabled]=useState(!!row.camera_view);
  const [view,setView]=useState(row.camera_view||{obstruction:'unknown'});
  const [receive,toggle]=useState(automatic||!!row.himawari);
  const [point,setPoint]=useState(row.himawari||{});
  const [items,update]=useState(row.himawari?.fixed_sources||[]);
  const [ageChanged,setAgeChanged]=useState(false);
  const satellite=draft.source==='satellite'&&draft.metric==='thermal_anomaly'&&(data.supports_himawari||!!row.himawari);
  const auto=satellite&&receive;
  const dedicated=!!data.himawari_pair&&draft.source_id===data.himawari_pair.source_id;
  const clearSatellite=dedicated&&row.bound&&!!row.himawari&&!receive;
  const satelliteSource=data.sources.some(s=>s.id===draft.source_id&&s.himawari);
  const satelliteRule=data.extractors.some(s=>s.id===draft.extractor_id&&s.himawari);
  const ready=data.supports_himawari&&satelliteSource&&satelliteRule;
  const age=auto&&!ageChanged&&!row.himawari&&(draft.max_age_seconds===3600||draft.max_age_seconds<1200)?
    1800:draft.max_age_seconds;
  const heatFields=auto?{himawari:heatValues(point,items)}:row.himawari?{himawari:null}:{};
  const camera=draft.source==='camera'&&(data.supports_camera_view||!!row.camera_view);
  const needsView=camera&&viewEnabled;
  const patch=next=>{
    if(data.himawari_pair&&next.source_id===data.himawari_pair.source_id){
      next={...next,...data.himawari_pair,source:'satellite',metric:'thermal_anomaly',threshold:null,business_keys:[]};
      toggle(true);
    }
    if('source_id' in next&&draft.source_id)setView({obstruction:'unknown'});
    if('entity_id' in next&&draft.entity_id){
      setView({...view,obstruction:'unknown'});setPoint({});update([]);
    }
    if(next.source&&contextTypes[draft.metric]&&next.source!==contextTypes[draft.metric])
      next={...next,metric:'smoke_detected',threshold:'',business_keys:[]};
    setDraft({...draft,...next});
  };
  const cameraFields=needsView?
    {camera_view:{...Object.fromEntries(sightFields.map(([key])=>[key,Number(view[key])])),obstruction:view.obstruction}}:
    row.camera_view?{camera_view:null}:{};
  const numeric=numbered(draft.metric),probability=draft.metric==='smoke_probability';
  const seconds=Number(age),threshold=Number(draft.threshold),minimum=auto?1200:60;
  const duplicate=!row.version&&data.grants.some(other=>dimensions.every(([,key])=>other[key]===draft[key]));
  const {options,selected,fixed}=usage(data,draft);
  const valid=(!dedicated||auto||clearSatellite)&&(!needsView||sightFields.every(f=>validSight(f,view[f[0]])))&&
    (!data.businesses||selected.length>0)&&!duplicate&&dimensions.every(([rows,key])=>data[rows].some(r=>r.id===draft[key]))&&
    Number.isInteger(seconds)&&seconds>=minimum&&seconds<=86400&&
    (!auto||(ready&&pointOK(point)&&items.length<=20&&items.every(heatOK)&&!repeatedHeat(items)))&&
    (!numeric||draft.threshold!==''&&draft.threshold!=null&&Number.isFinite(threshold)&&threshold>0&&(!probability||threshold<=1));
  const controls=<>
    <div className="ia-grant-fields">
      {dimensions.map(([rows,key,label])=><label key={key}>{label}
        <select aria-label={label} title={satellite&&draft[key]?sourceName(data[rows],draft[key]):undefined}
          disabled={row.version>0||(dedicated&&key==='extractor_id')} value={draft[key]} onChange={e=>patch({[key]:e.target.value})}>
          <option disabled value="">请选择</option>
          {data[rows].map(r=><option key={r.id} value={r.id}>
            {satellite&&r.himawari?shortName(r.name):r.name}</option>)}
        </select></label>)}
      <label>来源类型<select aria-label="来源类型" disabled={dedicated} value={draft.source} onChange={e=>patch({source:e.target.value})}>
        {Object.entries(kinds).map(([value,label])=><option key={value} value={value}>{label}</option>)}
      </select></label>
      <label>监测指标<select aria-label="监测指标" disabled={dedicated} value={draft.metric} onChange={e=>patch({metric:e.target.value,threshold:'',...(data.businesses?{business_keys:[]}:{})})}>
        {Object.entries(metrics).filter(([key])=>!contextTypes[key]||(contextTypes[key]===draft.source&&
          (data.supports_fire_context||key==='thermal_anomaly'&&(data.supports_himawari||row.himawari)))).map(([value,label])=><option key={value} value={value}
          disabled={!!data.businesses&&!usage(data,{metric:value}).options.length}>{label}</option>)}
      </select></label>
      {numeric&&<label>告警阈值{probability?'（大于 0，至多 1）':''}
        <input type="number" aria-label="告警阈值" min={0} max={probability?1:undefined} step="any"
          value={draft.threshold??''} onChange={e=>patch({threshold:e.target.value})}/>
      </label>}
      <label>数据有效期（秒）<input type="number" aria-label="数据有效期" min={minimum} max={86400}
        value={age} onChange={e=>{setAgeChanged(true);patch({max_age_seconds:e.target.value});}}/></label>
    </div>
    {(!Number.isInteger(seconds)||seconds<minimum||seconds>86400)&&<small>有效期需为 {minimum} 至 86400 秒的整数</small>}
    {satellite&&<section className="ia-sight ia-satellite">
      <div className="ia-bar"><label className="ia-check"><input type="checkbox" checked={receive}
        disabled={(!ready&&!receive)||(dedicated&&receive&&(!row.bound||!row.himawari))} onChange={e=>toggle(e.target.checked)}/>自动接收葵花九号</label>
        <small>JMA / NOAA</small></div>
      {!ready&&<small>{!data.supports_himawari?'自动接收暂不可用。':
        row.version?'此来源不支持自动接收，请返回监测来源接入葵花九号。':
        !satelliteSource?'请选择支持葵花九号的遥感影像来源。':'请选择支持葵花九号的识别能力。'}</small>}
      {auto&&ready&&<ReceptionFields {...{point,setPoint,items,update}}/>}
    </section>}
    {row.himawari&&!auto&&<small>{clearSatellite?'将清除监测点和固定热源设置。':'保存后将停止自动接收葵花九号。'}</small>}
    {camera&&<section className="ia-sight">
      <label className="ia-check"><input type="checkbox" checked={viewEnabled} onChange={e=>setViewEnabled(e.target.checked)}/>
        设置摄像头视野</label>
      {needsView&&<>
        <small>机位坐标 WGS84 · 朝向从正北顺时针计算</small>
        <CameraView view={view} update={setView}/>
      </>}
    </section>}
    {row.camera_view&&!needsView&&<small>保存后将移除此机位的视野设置。</small>}
    {data.businesses&&(fixed?!satellite&&<p className="ia-route">用于{selected[0].name}</p>:
      <fieldset className="ia-targets"><legend>用于哪些业务</legend>
        {!options.length&&<small>当前指标没有适用业务，请更换指标。</small>}
        {options.map(b=><label key={b.key} className="ia-check">
          <input type="checkbox" checked={selected.includes(b)} onChange={e=>patch({business_keys:
            options.filter(v=>v===b?e.target.checked:selected.includes(v)).map(v=>v.key)})}/>
          {b.name}</label>)}
      </fieldset>)}
    {draft.metric==='anomaly'&&<small>一般异常不触发火情告警</small>}
    {duplicate&&<small>此来源已绑定，请返回列表修改</small>}
  </>;
  const actions=<div className="ia-actions">
      {satellite&&fixed&&<small>用于{selected[0].name}</small>}
      <button disabled={busy} onClick={cancel}>取消</button>
      <button className="ia-primary" disabled={busy||!valid} onClick={()=>save(clearSatellite?
        {...row,himawari:null,bound:false}:{...draft,...cameraFields,...heatFields,
        threshold:numeric?threshold:null,max_age_seconds:seconds,bound:true,
        ...(data.businesses?{business_keys:selected.map(b=>b.key)}:{})})}>{clearSatellite?'停用并清除设置':row.bound?'保存来源':'保存并启用'}</button>
    </div>;
  if(satellite)return <div className="ia-heat-editor">
    <div className="ia-heat-scroll"><fieldset disabled={busy} className="ia-sight-editor">{controls}</fieldset></div>
    {actions}
  </div>;
  return <fieldset disabled={busy} className={camera?'ia-sight-editor':undefined}>{controls}{actions}</fieldset>;
}

function grantFields({subject,available,himawari_status,himawari,...fields}){
  return himawari?{...fields,himawari}:fields;
}
function ReceptionRefresh({url,requestJSON,setData,release,busy,setVerified}){
  const [attempt,refresh]=useState(0),[loading,wait]=useState(false),[failed,fail]=useState(false);
  useEffect(()=>{
    if(busy)return;
    let pending,timer,deadline;
    function schedule(){
      wait(false);
      timer=setTimeout(poll,30000);
    }
    async function poll(){
      const controller=new AbortController();
      pending=controller;
      deadline=setTimeout(()=>{
        controller.abort();
        setVerified(false);fail(true);schedule();
      },15000);
      try{
        const latest=await requestJSON(url,{cache:'no-store',signal:controller.signal});
        if(controller.signal.aborted)return;
        if(latest.release_id!==release||!Array.isArray(latest.grants))throw Error();
        setData(latest);setVerified(true);fail(false);
      }catch{
        if(!controller.signal.aborted){setVerified(false);fail(true);}
      }finally{
        if(!controller.signal.aborted){clearTimeout(deadline);schedule();}
      }
    }
    if(attempt)poll();else timer=setTimeout(poll,30000);
    return ()=>{pending?.abort();clearTimeout(deadline);clearTimeout(timer);};
  },[attempt,busy,url,requestJSON,release,setData,setVerified]);
  return <>
    <button type="button" disabled={busy||loading} onClick={()=>{wait(true);refresh(n=>n+1);}}>
      {loading?'正在刷新…':'刷新状态'}</button>
    {failed&&<small role="alert">接收状态未能更新，请重试。</small>}
  </>;
}

function MonitoringObject({busy,createObject,done,cancel}){
  const [value,change]=useState(''),[failure,failed]=useState(null);
  const name=value.trim();
  async function store(){
    if(busy||!name||name.length>100)return;
    const result=await createObject(name,failure?.created);
    if(result.error)failed(result);
    else done(result.latest,result.created.id);
  }
  return <fieldset className="ia-monitoring-object" disabled={busy}>
    <label>监测对象名称
      <input type="text" aria-label="监测对象名称" maxLength={100} autoFocus required value={value}
        onChange={e=>{change(e.target.value);failed(null);}}
        onKeyDown={e=>{
          if(e.key==='Enter'&&!e.nativeEvent.isComposing){e.preventDefault();store();}
        }}/>
    </label>
    <div className="ia-actions">
      <button type="button" className="ia-primary" disabled={!name||name.length>100} onClick={store}>
        {failure?.created?'重新核对':'保存对象'}</button>
      <button type="button" onClick={cancel}>取消</button>
    </div>
    {failure&&<small role="alert">{failure.error}</small>}
  </fieldset>;
}

function Monitoring({data,busy,save,resources,register,createObject,url,requestJSON,setData}){
  const [editing,edit]=useState(null);
  const [verified,setVerified]=useState(true);
  const [adding,add]=useState(false),[selectedId,select]=useState('');
  const missing=dimensions.filter(([rows])=>!data[rows].length).map(entry=>entry[2]);
  const canRegister=data.supports_himawari&&data.businesses?.some(b=>b.smoke);
  const addingObject=adding&&canRegister;
  const empty=canRegister&&!data.entities.length;
  const target=data.entities.find(r=>r.id===selectedId);
  function connect(latest,preferred=selectedId){
    if(!latest.entities.length)return;
    const {source_id,extractor_id}=latest.himawari_pair;
    const entity_id=latest.entities.some(r=>r.id===preferred)?preferred:
      latest.entities.length===1?latest.entities[0].id:'';
    const current=latest.grants.find(g=>g.source_id===source_id&&g.extractor_id===extractor_id&&g.entity_id===entity_id);
    const row=current?grantFields(current):{...newGrant(),source_id,extractor_id,entity_id};
    edit({row:{...row,source:'satellite',metric:'thermal_anomaly',threshold:null},automatic:true});
  }
  if(editing)return <GrantEditor {...editing} {...{data,busy,save}} cancel={()=>edit(null)}/>;
  return <>
    {addingObject?<MonitoringObject {...{busy,createObject}} cancel={()=>add(false)}
      done={(latest,id)=>{add(false);select(id);if(latest.himawari_pair)connect(latest,id);}}/>:
    <>{empty?<p className="ia-route">{data.himawari_pair?'葵花九号已登记。':''}请先添加要监测的林区或地块。</p>:
      canRegister&&target&&!data.himawari_pair?<p className="ia-route">已添加“{target.name}”，请选择监测来源。</p>:
      missing.length>0&&<div className="ia-route">暂无可用的{missing.join('、')}
        {resources&&<div className="ia-actions"><button type="button" disabled={busy} onClick={resources}>前往资源与能力</button></div>}</div>}
    <div className="ia-actions">
      {!missing.length&&<button className="ia-primary" disabled={busy}
        onClick={()=>edit({row:{...newGrant(),entity_id:target?.id||''}})}>添加监测来源</button>}
      {canRegister&&<button type="button" className={empty?'ia-primary':undefined}
        disabled={busy} onClick={()=>add(true)}>添加监测对象</button>}
      {canRegister&&<button disabled={busy} onClick={()=>data.himawari_pair?empty?add(true):connect(data):register(connect)}>
        {data.himawari_pair?'接入葵花九号':'登记并发布葵花九号'}</button>}
      {data.grants.some(g=>g.bound&&g.himawari)&&
        <ReceptionRefresh {...{url,requestJSON,setData,busy,setVerified}} release={data.release_id}/>}
    </div>
    {!data.grants.length&&!missing.length&&<p className="ia-empty">暂未设置监测来源</p>}</>}
    {data.grants.map((item,i)=>{
      const {subject,available}=item;
      const row=grantFields(item);
      const {options,selected}=usage(data,row);
      const unassigned=!!data.businesses&&!selected.length;
      const unavailable=dimensions.some(([rows,key])=>!data[rows].some(r=>r.id===row[key]));
      return <div className="ia-bar ia-grant" key={i}>
        <div><strong>{subject||sourceName(data.entities,row.entity_id)} · {row.himawari?
          shortName(sourceName(data.sources,row.source_id)):sourceName(data.sources,row.source_id)}</strong>
          <small>{sourceName(data.extractors,row.extractor_id)}{!row.himawari&&' · '+metrics[row.metric]}{numbered(row.metric)&&' ≥ '+row.threshold}</small>
          {row.camera_view&&<small>朝向 {row.camera_view.heading}° · 视场角 {row.camera_view.hfov}° ·
            有效距离 {row.camera_view.range_m} 米 · {obstacles[row.camera_view.obstruction]}</small>}
          {data.businesses&&<small>{!options.length?'请修改监测指标':unassigned?'请修改并选择适用业务':'用于'+selected.map(b=>b.name).join('、')}</small>}
          <small>{!row.bound?'已停用':unassigned?'待配置':available===false?'来源不可用':'已启用'} · 数据有效期 {row.max_age_seconds} 秒</small>
          {row.himawari&&<Reception key={JSON.stringify([data.release_id,row.source_id,row.entity_id,row.version])}
            point={row.himawari} bound={row.bound} status={item.himawari_status}
            name={subject||sourceName(data.entities,row.entity_id)}
            verified={verified&&!busy&&!addingObject} {...{url,requestJSON}}/>}
        </div>
        <div className="ia-actions">
          <button disabled={busy||addingObject||unavailable} onClick={()=>edit({row})}>修改</button>
          <button disabled={busy||addingObject||(!row.bound&&(unavailable||unassigned))} onClick={()=>
            !row.bound&&!row.himawari&&row.source_id===data.himawari_pair?.source_id?
              edit({row,automatic:true}):save({...row,bound:!row.bound})}>{row.bound?'停用':'启用'}</button>
        </div>
      </div>;
    })}
  </>;
}

function Panel({base,requestJSON,Photo,requestFile,smoke,onSaved,onClose,open,onApps,onResources}){
  const modal=useRef(null);
  const [tab,setTab]=useState(0),[attempt,refresh]=useState(0);
  const sources=tab===1;
  const [saved,reset]=useState(0);
  const [data,setData]=useState(null),[busy,setBusy]=useState(false);
  const [error,warn]=useState(''),[notice,say]=useState('');
  const url=tab>=4?null:base+['/automation','/observation-grants','/operations','/handovers'][tab];
  const load=()=>requestJSON(url,{cache:'no-store'});
  useEffect(()=>{
    const dialog=modal.current;
    dialog.showModal();return ()=>dialog.close();
  },[]);
  useEffect(()=>{
    if(!url)return;
    const controller=new AbortController();
    requestJSON(url,{cache:'no-store',signal:controller.signal}).then(status=>{
      if(!controller.signal.aborted)setData(status);
    }).catch(()=>{if(!controller.signal.aborted)warn('读取失败，请重试。');});
    return ()=>controller.abort();
  },[url,attempt,requestJSON]);
  function read(next){
    setData(null);warn('');say('');setTab(next);refresh(n=>n+1);
  }
  async function createObject(name,created){
    setBusy(true);warn('');say('');
    try{
      created=created||await requestJSON(url+'/monitoring-objects',{method:'POST',body:JSON.stringify({name})});
      const latest=await load();
      if(latest.release_id!==data.release_id||!latest.supports_himawari||
        !created?.id||created.name!==name||!latest.entities.some(r=>r.id===created.id&&r.name===created.name)){
        return {created,error:'监测对象未在当前清单中找到，请重新核对。'};
      }
      setData(latest);onSaved();
      return {latest,created};
    }catch(e){
      const error=created?'对象已提交，暂时未能读取，请重新核对。':
        e.status===409?'已有同名监测对象，请选择原对象或更换名称。':
        e.status===403?'当前账号无权添加监测对象。':e.status===404?'监测对象或应用不存在，请重新读取。':
        e.status===422?'请核对监测对象名称，最多 100 字。':'暂时无法确认保存结果，请重试。';
      return {created,error};
    }finally{setBusy(false);}
  }
  async function register(connect){
    if(busy)return;
    setBusy(true);warn('');say('');
    try{
      const pair=await requestJSON(url+'/himawari',{method:'POST'});
      const latest=await load();
      if(latest.release_id!==data.release_id||!latest.supports_himawari||
        !['source_id','extractor_id'].every(k=>pair[k]&&pair[k]===latest.himawari_pair?.[k])||
        !latest.sources.some(s=>s.id===pair.source_id&&s.himawari)||
        !latest.extractors.some(s=>s.id===pair.extractor_id&&s.himawari))throw Error();
      setData(latest);connect(latest);onSaved();
    }catch(e){
      warn(e.status===403?'当前账号无权发布监测来源。':'暂时无法确认葵花九号是否已登记，请重新读取。');
    }finally{setBusy(false);}
  }
  async function save(body){
    if(busy)return;
    setBusy(true);warn('');say('');
    let written=false;
    try{
      const payload=sources&&data.release_id?{...body,release_id:data.release_id}:body;
      await requestJSON(url,{method:sources?'PUT':'POST',body:JSON.stringify(payload)});
      written=true;
      const latest=await load();
      const expectedModel='reasoning_model_id' in body?body.reasoning_model_id:data.reasoning_model_id;
      if(sources?latest.release_id!==data.release_id||!latest.grants.some(item=>Object.entries(body).every(([key,value])=>
        key==='version'?item.version===value+1:key==='camera_view'?savedSight(item[key],value):
        key==='himawari'?savedHeat(item[key],value):key==='business_keys'?
          JSON.stringify(item[key])===JSON.stringify(value):item[key]===value)):
        latest.enabled!==body.enabled||(latest.reasoning_model_id??null)!==(expectedModel??null)){
        throw Error();
      }
      setData(latest);reset(n=>n+1);say('已保存');onSaved();
    }catch(e){
      warn(written?'已提交，暂时无法核对结果。':e.status===409?'记录已更新，请重新读取。':
        e.status===422&&body.himawari?'请核对监测点是否在葵花九号覆盖范围内，并检查固定热源。':
        e.status===422?'请核对所选内容和填写的数值。':'暂时无法确认保存结果，请重新读取。');
    }finally{setBusy(false);}
  }
  return <dialog className="ia-control" ref={modal} aria-label="智能体管理" onCancel={e=>{e.preventDefault();if(!busy)onClose();}}>
    <div className="ia-bar"><h2>智能体管理</h2><button disabled={busy} onClick={onClose}>关闭</button></div>
    <div className="ia-filters" aria-label="管理内容">{['办理设置','监测来源','运行检查','岗位交接','飞行服务',...(smoke?['视频值守']:[])].map((label,i)=>
      <button key={label} disabled={busy} aria-pressed={tab===i}
        onClick={()=>{if(tab!==i)read(i);}}>{label}</button>)}</div>
    {error&&<div role="alert">{error}<button disabled={busy} onClick={()=>read(tab)}>重新读取</button></div>}
    {busy&&<p role="status">正在保存…</p>}
    {notice&&<p className="ia-notice" role="status">{notice}</p>}
    {url&&!data&&!error&&<p role="status">正在读取…</p>}
    {tab===5&&<IndustryVideo {...{base,requestJSON,Photo,requestFile,busy,setBusy}} openTask={id=>{onClose();open(id);}}
      sources={()=>read(1)} settings={()=>read(0)}/>}
    {tab===4&&<IndustryAircraftGateway {...{base,requestJSON}} locked={busy} onBusy={setBusy}/>}
    {tab===3&&data&&<IndustryHandover {...{url,data,busy,requestJSON,setBusy}} refresh={()=>read(3)}
      onVerified={(latest,msg)=>{setData(latest);say(msg);reset(n=>n+1);onSaved();}} key={saved}/>}
    {data&&tab<3&&(tab===2?<Operations data={data} refresh={()=>read(2)} settings={()=>read(0)} sources={()=>read(1)}
      roles={data.staff.inactive.length?()=>read(3):onApps&&(()=>{onClose();onApps();})} open={id=>{onClose();open(id);}}/>:
      sources?<Monitoring key={saved} {...{data,busy,save,register,createObject,url,requestJSON,setData}} resources={onResources&&(()=>{onClose();onResources();})}/>:
      <Summary key={data.revision} {...{data,busy,save}}/>)}
  </dialog>;
}

export default function AgentManagement(props){
  const [opened,open]=useState(false);
  return <>
    <button disabled={props.locked} onClick={()=>open(true)}>智能体管理</button>
    {opened&&<Panel {...props} onClose={()=>open(false)}/>}
  </>;
}
