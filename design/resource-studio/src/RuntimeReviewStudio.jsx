import CandidateObservationScopeSummary from './CandidateObservationScopeSummary';
import RelationTypesEditor,{RelationTypeSummary} from './RelationTypesEditor';
import DataRequirementsSummary from './DataRequirementsSummary';
import {relationTypeProblems,renameObjectRelations,relatedObjectTypes} from './relation-contract.mjs';
import React,{useEffect,useRef,useState} from 'react';
import {json} from './runtime-api';
import {businessNames} from './business-schema';
import {flowFor} from './setup-schema';
import {CitationView} from './UnderstandingDialog';
import {objectFieldKinds as kinds,objectTypeSchemaV170,checkedObjectTypeV170,configuredObjects,schemaObjects,numericObjectField,changeObjectField,originChanges,suggestedUnitText,detachObjectOrigin,renameObjectDefinition,protectedObjectDefinition,verifyObjectTypeSnapshotV170} from './setup-object-proposals.mjs';
import {generationBody,generationScope,generationScopeKey,listGenerations,readGeneration,stageGeneration,requireGenerationIdentity,verifyGenerationReceipt,confirmGeneration,settleGeneration} from './instance-generation.mjs';
import AutomationRuntimePanel,{AutomationRuntimeEntry} from './AutomationRuntimePanel';
import {automationLocalScopes} from './business-automation-v242.mjs';
const starter=name=>({name,fields:[{label:'名称',kind:'文本',required:true,unit:null}]});
const instanceLabel=instance=>instance.name+' · '+instance.domain+' · 创建于 '+new Date(instance.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
function ObjectOriginSummary({object,origin}){
 if(!origin)return null;if(protectedObjectDefinition(object,origin))return <p>此对象与已采用的业务结构和来源记录共同保存。修改名称、字段或身份说明，请返回业务结构核对后重新采用；生成版本仍由服务器核对原始采用记录。</p>;if(!origin.object||!Array.isArray(origin.object.fields))return <p className="error">原建议来源记录无法读取，请核对来源；不能按该记录证明当前定义。</p>;const original=origin.object,changes=originChanges(object,original);
 return <details><summary>{changes.length?'来源建议已人工调整':'查看对象与字段的原建议来源'}</summary>{changes.length>0&&<><p>当前定义已人工调整；原引用说明当时建议，不证明改值。修改仍需按当前业务核对。</p><ul>{changes.map((change,i)=><li key={i}>{change}</li>)}</ul></>}<h4>原建议：{original.name}</h4>{original.citations?.map((citation,i)=><CitationView citation={citation} key={i}/>)}{original.inference_reason&&<p>系统推断：{original.inference_reason}</p>}{original.fields.map((field,i)=><article key={field.label+':'+i}><strong>{field.label}</strong><p>原建议类型：{field.kind} · {field.required?'必填':'可选'} · 单位：{suggestedUnitText(field)}</p>{field.citations?.map((citation,j)=><CitationView citation={citation} key={j}/>)}{field.inference_reason&&<p>系统推断：{field.inference_reason}</p>}</article>)}</details>;
}
export function ObjectIdentitySummary({object}){
 if(object?.schema!==objectTypeSchemaV170&&object?.contract_schema!==objectTypeSchemaV170)return null;
 try{checkedObjectTypeV170(object.schema===objectTypeSchemaV170?object:{schema:objectTypeSchemaV170,name:object.name,fields:object.fields.map(({key,...field})=>field),business_identity:object.business_identity,platform_identity_confirmation:object.platform_identity_confirmation});}catch{return <p className="error" role="alert">此版本的对象身份说明不完整，请核对原生成记录。</p>;}
 const identity=object.business_identity,confirmation=object.platform_identity_confirmation;
 return <div aria-label={object.name+'的对象身份说明'}><p><strong>业务标识：</strong>{identity.status==='referenced'?'已有字段引用：'+identity.field_labels.join('、')+'；仍须按业务核对其含义和唯一性。':'目前尚未明确，不能据此认定原资料没有业务标识。'}</p><p>{identity.explanation}</p><p><strong>平台记录身份：</strong>{confirmation.acknowledge_platform_identity===true&&confirmation.object_name===object.name?'已确认由系统为每条记录独立生成，不占用业务字段，也不代表业务编号或业务唯一性。':'尚未核对，不能据此生成。'}</p>{object.fields.every(field=>field.required===false)&&<p>业务字段均为可选，允许先登记记录、再补充属性；未填写不等于允许填入空值。</p>}</div>;
}
export function ObjectVersionSummary({snapshot}){
 const objects=(Array.isArray(snapshot?.object_types)?snapshot.object_types:[]).filter(object=>object?.contract_schema===objectTypeSchemaV170);
 return objects.length>0&&<div><h3>此版本的对象与身份约定</h3>{objects.map((object,index)=><article key={typeof object.key==='string'?object.key:index}><h4>{typeof object.name==='string'?object.name:'对象说明待核对'}</h4><ObjectIdentitySummary object={object}/>{Array.isArray(object.fields)&&object.fields.every(field=>field&&typeof field.label==='string'&&typeof field.required==='boolean'&&(field.unit===null||typeof field.unit==='string'))&&<p>{object.fields.map(field=>field.label+'（'+(field.required?'必填':'可选')+(field.unit===null?'':'，'+field.unit)+'）').join('、')}</p>}</article>)}</div>;
}
function PublicObservationSummary({snapshot,historical=false}){
 const resources=snapshot?.resources;
 if(!Array.isArray(resources))return <div><h3>公开观测来源</h3><p>此版本没有可核对的资源清单，不能推定是否已绑定公开来源。</p></div>;
 const sources=resources.filter(item=>item?.protocol==='PUBLIC_OBSERVATION');
 return <div aria-label="公开观测来源摘要"><h3>{historical?'此版本绑定的公开观测来源':'本次配置的公开观测来源'}</h3><p>{historical?'以下为生成时固定的来源绑定和当时的服务器核对结果，不代表当前画面可用或当前发布状态。':'以下来源来自本次服务器检查；服务器核对登记、发布状态及绑定版本，不代表实时数据已成功读取。'}</p>{!sources.length?<p>此配置未绑定公开观测来源。</p>:sources.map((source,index)=>{const proof=source.backend_source_proof,details=source.details||{},matched=!!proof&&proof.source_id===details.public_source_id&&proof.manifest_hash===details.manifest_hash;return <article className="media-form" key={source.id||index}><h4>{source.name||'未命名公开来源'}</h4><p>{matched?(historical?'生成时已核对发布版本并固定绑定':'已通过发布版本和绑定核对'):'未通过发布版本与绑定核对，请返回资源页检查。'}</p><p>公开来源 · 只读 · 实际数据是否可用以读取结果为准</p></article>})}</div>;
}
const sensorFields={record_key:'数据编号',device_key:'设备编号',time_key:'采集时间',values_key:'测量值',units_key:'报文单位'};
function SensorSourceSummary({snapshot,historical=false}){
 const sources=snapshot.sensor_sources;
 return <div><h3>{historical?'此版本保存的传感来源':'已保存的传感来源'}</h3>
  {sources===undefined?<p>此历史版本未保存传感来源摘要；来源是否已配置需重新检查，不能按历史版本推定。</p>:<>
   <p>{historical?'下列内容固定在生成时的版本，不代表来源当前状态。':'本次检查读取当前工作区的服务器记录；修改来源或业务关联后需重新检查。'}来源配置与业务流程分别管理。此处是工作区资源清单；生成实例不会启动接收、发送设备指令或自动建立业务关联。</p>
   {(snapshot.sensor_source_issues||[]).map((issue,i)=><p className="error" role="alert" key={i}>{issue}</p>)}
   {!sources.length?<p>尚未保存本类型传感来源；公开摄像头和遥感资料请查看下方“公开观测来源”摘要。</p>:sources.map(source=><article className="media-form" key={source.id}>
    <h4>{source.name}</h4><p><strong>{source.status==='active'?'接收已授权':source.status==='paused'?'接收已暂停':'接收状态待核对'}</strong> · 第 {source.version} 版 · 实际连接尚未确认</p>
    {source.summary_status==='needs_review'?<p>此来源的配置异常或超限，未经核对的内容未展示；保存实例不会使此来源成为可用能力。</p>:<>
     <p>{source.binding_status==='unbound'?'尚未关联业务对象；可先生成实例、登记对象，再按实际用途确认关联。':source.binding_status==='partially_bound'?'部分主题已有确认关联，其余主题尚未关联业务对象。':'全部主题已有确认关联；业务处理是否可用仍需在来源页核对。'}来源的测量字段与单位不会自动转换成业务对象字段。</p>
     {Array.isArray(source.associations)&&<p>此版本保存 {source.associations.length} 个业务对象关联，其中 {source.associations.filter(x=>x.status==='active'&&!x.needs_review).length} 个未暂停且来源约定一致。每个关联分别保留规则和字段版本；关联详情与处理范围请在资源页核对。</p>}
     <details><summary>核对主题、设备和测量字段（{Object.keys(source.topics).length} 个主题）</summary>
      <p style={{overflowWrap:'anywhere'}}>代理地址：{source.broker}</p>
      {Object.entries(source.topics).map(([topic,device])=><p style={{overflowWrap:'anywhere'}} key={topic}><strong>主题 {topic}</strong> · 设备编号 {device} · {source.bound_topics.includes(topic)?'已确认关联':'尚未关联'}</p>)}
      {Object.entries(source.mapping).map(([input,spec])=><p style={{overflowWrap:'anywhere'}} key={input}>报文字段 {input} → 测量字段 {spec.attribute} · 单位：{spec.unit||'未声明'}</p>)}
      <p style={{overflowWrap:'anywhere'}}>报文位置：{Object.entries(source.fields).map(([key,value])=>sensorFields[key]+'：'+value).join('；')}</p>
     </details>
    </>}
   </article>)}
  </>}
 </div>;
}
// The industry directory shares its workspace-bound requester with the launcher.
// Legacy instances have different permissions and cannot be treated as applications.
function usePublishedApps(request,dialogOpen) {
 const [result,setResult]=useState(null);
 const [retry,refresh]=useState(0);
 useEffect(()=>{
  if(!request||dialogOpen)return;
  const controller=new AbortController();
  const {signal}=controller;
  setResult(null);
  (async()=>{
   try{
    const rows=await request('/industry-apps',{signal});
    if(!Array.isArray(rows)||rows.some(row=>!row?.name||!/^[a-f0-9-]{36}$/.test(row.id)))throw Error();
    if(!signal.aborted)setResult({request,rows});
   }catch{
    if(!signal.aborted)setResult({request,rows:[],error:'暂时无法读取业务应用。'});
   }
  })();
  return ()=>controller.abort();
 },[request,dialogOpen,retry]);
 const data=result?.request===request?result:null;
 return {rows:data?.rows||[],error:data?.error,loading:!!request&&!data,refresh:()=>refresh(n=>n+1)};
}

function PublishedApps({apps,industry,reviewed,admin,disabled,Btn,onEdit}){
 const pending=useRef(null);
 const [entering,setEntering]=useState('');
 const [message,setMessage]=useState('');
 useEffect(()=>()=>pending.current?.abort(),[industry.request,industry.dialogOpen]);
 async function enter(app){
  if(pending.current)return;
  const controller=new AbortController();
  pending.current=controller;
  setMessage('');setEntering(app.id);
  try{await industry.onEnter(app,controller.signal);}
  catch(e){if(!controller.signal.aborted)setMessage(e.message||'暂时无法进入，请重试。');}
  finally{pending.current=null;if(!controller.signal.aborted)setEntering('');}
 }
 const locked=disabled||!!entering;
 const available=reviewed.filter(item=>!item.issue);
 return <section aria-label="业务应用">
  <div className="page-heading">
   <div><h1>业务应用</h1>{admin&&reviewed.length>0&&<p>已核对 {available.length} 项业务
    {!!(reviewed.length-available.length)&&' · '+(reviewed.length-available.length)+' 项待补充'}</p>}</div>
   <div className="row">
    <Btn disabled={locked||apps.loading} onClick={()=>{setMessage('');apps.refresh();}}>刷新列表</Btn>
    {admin&&(apps.rows.length>0||available.length>0)&&<Btn primary disabled={locked||apps.loading||!!apps.error}
      onClick={()=>industry.onManage()}>{apps.rows.length?'发布与版本':'发布业务应用'}</Btn>}
    {admin&&!apps.rows.length&&!available.length&&!apps.loading&&!apps.error&&
     <Btn primary disabled={locked} onClick={()=>onEdit(1)}>核对业务流程</Btn>}
   </div>
  </div>
  {apps.loading?<p role="status">正在读取业务应用…</p>:apps.error?<p className="error" role="alert">{apps.error}</p>:
   !apps.rows.length&&<p>{!admin?'暂无可进入的业务应用。':available.length?'还没有已发布的应用。':'请先核对业务流程。'}</p>}
  {message&&<p role="alert" className="error">{message}</p>}
  {apps.rows.map(app=><article className="setup-launch" key={app.id}>
   <div><strong>{app.name}</strong><p>{app.domain} · {app.business_count} 项业务
    {app.release_number?' · 第 '+app.release_number+' 版':''}</p></div>
   <Btn primary={!admin} disabled={locked} onClick={()=>enter(app)}>{entering===app.id?'进入中…':'进入应用'}</Btn>
  </article>)}
 </section>;
}

export default function RuntimeReviewStudio({industry,initialInstanceId,workspace,onCommit,onSave,onEdit,onWorkspace,onRegisterGuard,Btn,Field,account}){
 let objects=[],objectIssue='';try{objects=configuredObjects(workspace);}catch(e){objectIssue=e.message;}
 const bindings=workspace.instanceRoleBindings||{},origins=workspace.instanceObjectOrigins||{},scope=generationScope(account),scopeKey=generationScopeKey(scope);
 const roles=[...new Set(businessNames(workspace).flatMap(b=>flowFor(workspace,b).steps.filter(s=>s.agent==='人工确认').map(s=>s.role)).filter(Boolean))];
 const [members,setMembers]=useState([]),[instances,setInstances]=useState([]),[selected,setSelected]=useState(initialInstanceId||''),[releases,setReleases]=useState([]),[preview,setPreview]=useState(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[enabled,setEnabled]=useState([]),[consent,setConsent]=useState(false),[unlink,setUnlink]=useState(null);
 const [journals,setJournals]=useState([]),[journalError,setJournalError]=useState(''),[allowAnother,setAllowAnother]=useState(false),[sessionScope,setSessionScope]=useState(''),[currentRole,setCurrentRole]=useState(account.role);
 const current=useRef(null),viewEpoch=useRef(0),generating=useRef(false),configuration=JSON.stringify(workspace),canEdit=currentRole!=='viewer'&&account.role!=='viewer';if(current.current&&(current.current.scopeKey!==scopeKey||current.current.configuration!==configuration))viewEpoch.current++;current.current={scopeKey,configuration,selected,preview,epoch:viewEpoch.current};
 const automationGuards=useRef(new Map()),automationState=useRef();automationState.current={scopeKey,busy,sessionScope};
 const [automationRecoveryOpen,setAutomationRecoveryOpen]=useState(null),[automationRecoveryReads,setAutomationRecoveryReads]=useState(0);
 function automationSafe(except=null){try{for(const [key,guard] of automationGuards.current)if(key!==except&&guard()!==true)return false;return true;}catch{return false;}}
 function requireAutomationSafe(){if(!automationSafe())throw Error('自动处理原申请或准备稿尚待保留，请先在原业务卡核对，未离开或更换实例。');}
 function registerAutomation(key,fn,previous){if(fn)automationGuards.current.set(key,fn);else if(!previous||automationGuards.current.get(key)===previous)automationGuards.current.delete(key);}
 useEffect(()=>{const key=scopeKey,guard=()=>automationState.current.scopeKey===key&&automationState.current.sessionScope===key&&!automationState.current.busy&&!generating.current&&automationSafe();onRegisterGuard?.(guard);return()=>onRegisterGuard?.(null,guard);},[scopeKey,onRegisterGuard]);
 function hideAutomationIdentity(){setSessionScope('');setInstances([]);setReleases([]);setMembers([]);setNotice('');setError('当前账号或工作区需要重新核对，已隐藏原实例和自动处理记录；本机稿与原申请仍在原范围。');}
 async function openBusinessWorkspace(taskId=null,entryCheck=null){requireAutomationSafe();if(entryCheck)entryCheck();await onWorkspace(selected,taskId,entryCheck);}
 async function editStep(step){try{requireAutomationSafe();await onEdit(step);}catch(e){setError(e.message);}}
 function openOldAutomation(key){try{if(automationRecoveryOpen&&automationRecoveryOpen!==key){const guard=automationGuards.current.get(automationRecoveryOpen);if(guard&&guard()!==true)throw Error('原启停申请或本机稿仍待核对，请先在已打开的先前业务记录中恢复。');}setAutomationRecoveryOpen(key);}catch(e){setError(e.message);}}
 useEffect(()=>{setPreview(null);setConsent(false);setUnlink(null);setAllowAnother(false);},[configuration]);
 useEffect(()=>{let active=true;setSessionScope('');setJournals([]);setPreview(null);setMembers([]);setInstances([]);setReleases([]);setNotice('');setError('');setJournalError('');setSelected(initialInstanceId||'');setEnabled([]);setConsent(false);setAllowAnother(false);
  (async()=>{const identity=await json('/me');if(!active||current.current.scopeKey!==scopeKey)return;requireGenerationIdentity(identity,scope);setCurrentRole(identity.role);setSessionScope(scopeKey);const rows=refreshJournals();try{await load();}catch(e){if(active&&current.current.scopeKey===scopeKey)setError(e.message);}for(const row of rows.filter(row=>row.value.status!=='saved')){if(!active)return;try{await recoverGeneration(row,false,false);}catch(e){if(active&&current.current.scopeKey===scopeKey)setError(e.message);}}})().catch(e=>{if(active&&current.current.scopeKey===scopeKey)setError(e.message);});return ()=>{active=false;};
 },[scopeKey]);
 function assertCurrent(original,configurationToo=false){if(current.current.scopeKey!==original.scopeKey)throw Error('登录账号或工作区已变化，原请求与人稿保留。');if(configurationToo&&(current.current.configuration!==original.configuration||current.current.selected!==original.selected||current.current.preview!==original.preview||viewEpoch.current!==original.epoch))throw Error('配置、检查结果或实例选择已变化，请重新检查后生成。');}
 function advanceView(){viewEpoch.current++;current.current.epoch=viewEpoch.current;}
 async function identityFor(original,admin=false){const identity=await json('/me');assertCurrent(original);try{requireGenerationIdentity(identity,scope,admin);}catch(e){if(identity?.workspace_id!==scope.workspace_id||identity?.user_id!==scope.actor_id){setSessionScope('');setJournals([]);setPreview(null);setReleases([]);setNotice('');}throw e;}setCurrentRole(identity.role);return identity;}
 function refreshJournals(){try{const rows=listGenerations(localStorage,scope);setJournals(rows);setJournalError('');return rows;}catch(e){setJournalError(e.message);throw e;}}
 async function load(){const original={...current.current};const [m,i]=await Promise.all([json('/instances/members'),json('/instances')]);assertCurrent(original);setMembers(m);setInstances(i);if(original.selected){const rows=await json('/instances/'+original.selected+'/releases');assertCurrent(original);if(current.current.selected===original.selected)setReleases(rows);}}
 async function act(fn){setBusy(true);setError('');try{await fn();}catch(e){setError(e.message);}finally{setBusy(false);}}
 function changeObjects(next){if(canEdit&&!objectIssue)onCommit({...workspace,instanceObjects:schemaObjects(next)});}
 function removeObject(index){if(!canEdit||objectIssue)return;const name=objects[index].name;if(protectedObjectDefinition(objects[index],origins[name])){setError('已采用对象须在业务结构中核对，不能在生成页移除其定义或来源。');return;}if(relatedObjectTypes(workspace,name).length){setError('此对象类型仍被关系使用，请先修改或移除相关关系，再移除此对象。');return;}const nextOrigins={...origins};delete nextOrigins[name];onCommit({...workspace,instanceObjects:schemaObjects(objects.filter((_,i)=>i!==index)),instanceObjectOrigins:nextOrigins});}
 async function unlinkOrigin(){await act(async()=>{if(!canEdit||!unlink||JSON.stringify(origins[unlink.name])!==unlink.signature)throw Error('对象来源已变化，请重新核对解除范围。');if(onCommit(detachObjectOrigin(workspace,unlink.name))===false)throw Error('当前配置尚不能保存，请先处理保存问题。');setUnlink(null);await onSave();setNotice('已按人工定义保存并解除建议关联；原分析和配置历史保留。');});}
 function changeType(index,key,value){if(!canEdit||objectIssue)return;if(protectedObjectDefinition(objects[index],origins[objects[index].name])){setError('已采用对象的字段和身份说明须在业务结构中核对，请返回修改后重新采用。');return;}if(key==='name'){const oldName=objects[index].name,count=relatedObjectTypes(workspace,oldName).length;onCommit(renameObjectRelations(renameObjectDefinition(workspace,index,value),oldName,value));if(count)setNotice('对象更名已同时更新 '+count+' 个关系端点；原建议来源保留，请核对关系定义。');return;}changeObjects(objects.map((x,i)=>i===index?{...x,[key]:value}:x));}
 function changeField(index,field,key,value){changeType(index,'fields',objects[index].fields.map((f,i)=>i===field?changeObjectField(f,key,value):f));}
 async function choose(identity){requireAutomationSafe();advanceView();const original={...current.current};setSelected(identity);current.current.selected=identity;setPreview(null);current.current.preview=null;setReleases([]);setConsent(false);setEnabled([]);setAllowAnother(false);if(identity){const rows=await json('/instances/'+identity+'/releases');assertCurrent(original);if(current.current.selected===identity&&current.current.epoch===original.epoch)setReleases(rows);}}
 async function check(){await act(async()=>{requireAutomationSafe();if(objectIssue)throw Error(objectIssue);advanceView();const original={...current.current};const issues=relationTypeProblems(workspace,objects);if(issues.length)throw Error(issues.join(' '));await identityFor(original);assertCurrent(original,true);const revision=await onSave();assertCurrent(original,true);const value=await json('/instances/check',{method:'POST',body:JSON.stringify({revision,objects,role_bindings:bindings,...(original.selected?{instance_id:original.selected}:{})})});assertCurrent(original,true);verifyObjectTypeSnapshotV170(objects,value);setPreview({...value,checked_revision:revision});setEnabled(value.businesses.filter(b=>b.available).map(b=>b.id));setNotice('检查已完成；请核对实际可启用的业务和仍需补齐的能力。');});}
 async function adoptGeneration(journal,verified,original,showResult){assertCurrent(original);const confirmed=confirmGeneration(localStorage,journal,verified,()=>assertCurrent(original));refreshJournals();setNotice('服务器已返回第 '+verified.release.release_number+' 版保存回执；正在读回同一版本，原请求继续保留。');
  const readback=await json('/instances/generation-requests/'+journal.value.body.request_id);assertCurrent(original);const repeated=await verifyGenerationReceipt(confirmed,readback);assertCurrent(original);if(!repeated)throw Error('服务器已返回保存回执，但尚未读回同一版本；原请求保留，请核对原回执。');const saved=repeated.release;settleGeneration(localStorage,confirmed,saved,()=>assertCurrent(original));refreshJournals();
  let detail='',rows=null;try{rows=await json('/instances/'+saved.instance_id+'/releases');assertCurrent(original);}catch(e){assertCurrent(original);detail='版本清单暂未刷新；原保存回执和版本摘要已保留。';}
  const latestResult=rows?.[0]?.id===saved.id,show=showResult&&latestResult&&current.current.selected===original.selected&&viewEpoch.current===original.epoch;if(show){setSelected(saved.instance_id);current.current.selected=saved.instance_id;setReleases(rows);setEnabled(rows[0].available_business_ids);setConsent(false);setAllowAnother(false);}else if(rows&&!latestResult)detail+='已核对历史第 '+saved.release_number+' 版；当前版本与启用选择保持原状。';
  try{const listing=await json('/instances');assertCurrent(original);setInstances(listing);}catch(e){assertCurrent(original);detail+='实例清单暂未刷新，可重新读取记录。';}setNotice('第 '+saved.release_number+' 版已保存并读回核对。'+detail+(show?'生成不会启动设备或自动业务节点。':'当前实例选择与草稿保留，可从生成记录查看原结果。'));
 }
 async function recoverGeneration(originalJournal,mayPost,showResult=true){if(showResult)requireAutomationSafe();const original={...current.current};await identityFor(original);let journal=readGeneration(localStorage,scope,originalJournal.value.body.request_id);if(!journal)throw Error('原生成恢复记录尚未完整保存，未发送请求。');const response=await json('/instances/generation-requests/'+journal.value.body.request_id);assertCurrent(original);const verified=await verifyGenerationReceipt(journal,response);assertCurrent(original);if(verified){await adoptGeneration(journal,verified,original,showResult);return true;}
  if(journal.value.status!=='pending')throw Error('此前已收到保存回执，目前服务器尚不能确认；原回执保留，不能另行提交此编号。');
  if(!mayPost){setNotice('原生成请求尚未查到保存回执，原编号与内容已保留；恢复时将再次核对账号权限。');return false;}
  await identityFor(original,true);assertCurrent(original);if(localStorage.getItem(generationKeyFor(journal))!==journal.raw)throw Error('另一页面已更新原请求，请重新读取。');const value=await json('/instances',{method:'POST',body:journal.value.exact_body});assertCurrent(original);const accepted=await verifyGenerationReceipt(journal,value);if(!accepted)throw Error('服务器尚未确认原请求，原编号与内容保留。');await adoptGeneration(journal,accepted,original,showResult);
 }
 function generationKeyFor(journal){return 'ga-instance-generation:'+generationScopeKey(journal.value.scope)+':'+journal.value.body.request_id;}
 async function generate(){if(generating.current)return;generating.current=true;try{await act(async()=>{requireAutomationSafe();if(industryFirst&&!selected)throw Error('请在业务应用中发布。');if(busy||!consent||!preview||currentRole!=='admin'||journalError)throw Error('请先核对当前配置与生成权限。');const original={...current.current};const pending=refreshJournals().filter(row=>row.value.status!=='saved');if(pending.length&&!allowAnother)throw Error('请先恢复原请求，或明确保留原请求后发起另一次生成。');await identityFor(original,true);assertCurrent(original,true);const revision=await onSave();assertCurrent(original,true);if(revision!==preview.checked_revision)throw Error('服务器配置版本已变化，请重新检查后生成。');const body=generationBody({revision,objects,role_bindings:bindings,instance_id:selected||null,confirmed_configuration_hash:preview.configuration_hash});const journal=await stageGeneration(localStorage,scope,body,{name:instance?.name||workspace.instanceProfile?.name||'',preview:{revision,configuration_hash:preview.configuration_hash}},()=>assertCurrent(original,true));refreshJournals();setAllowAnother(false);
  try{await recoverGeneration(journal,true);}catch(e){try{const unchanged=readGeneration(localStorage,scope,body.request_id);if(unchanged?.value.status==='pending'&&await recoverGeneration(unchanged,false))return;}catch{}throw e;}
 });}finally{generating.current=false;}}
 async function editSensorSources(){await editStep(2);if(new URLSearchParams(location.search).get('view')==='resources'){const url=new URL(location.href);url.searchParams.set('category','sensor');history.replaceState(null,'',url);window.dispatchEvent(new PopStateEvent('popstate'));}}
 const latest=releases[0],instance=instances.find(x=>x.id===selected),activeRelease=releases.find(x=>x.id===instance?.active_release_id);
 const recoveryIndex=instance?.active_release_id?automationLocalScopes(localStorage,account,instance.id,instance.active_release_id):{scopes:[],error:''},activeAutomationIds=new Set(activeRelease?.snapshot.businesses.filter(b=>instance.enabled_business_ids?.includes(b.id)).map(b=>b.id)||[]),oldAutomationScopes=recoveryIndex.scopes.filter(x=>!activeAutomationIds.has(x.business_id)),recoverySignature=JSON.stringify([selected,automationRecoveryReads,recoveryIndex.error,oldAutomationScopes]);
 useEffect(()=>{const entries=[];if(recoveryIndex.error){const key=scopeKey+':'+selected+':automation-recovery-error',guard=()=>false;automationGuards.current.set(key,guard);entries.push([key,guard]);}for(const row of oldAutomationScopes){const key=scopeKey+':'+selected+':recovery:'+row.business_id;if(row.unresolved&&!automationGuards.current.has(key)){const guard=()=>false;automationGuards.current.set(key,guard);entries.push([key,guard]);}}return()=>{for(const[key,guard]of entries)if(automationGuards.current.get(key)===guard)automationGuards.current.delete(key);};},[scopeKey,recoverySignature]);
 const published=industry&&account.role!=='viewer'&&currentRole!=='viewer'&&sessionScope===scopeKey;
 const apps=usePublishedApps(published?industry.request:null,industry?.dialogOpen);
 const reviewed=published?industry.reviewed:[];
 const hasCandidates=businessNames(workspace).some(name=>workspace.flows?.[name]?.candidateKey);
 const industryFirst=published&&(hasCandidates||reviewed.length>0||apps.rows.length>0||apps.loading||!!apps.error);
 const ownJournals=journals.filter(row=>generationScopeKey(row.value.scope)===scopeKey),pendingJournals=ownJournals.filter(row=>row.value.status!=='saved');
 async function activate(){await act(async()=>{requireAutomationSafe();const result=await json('/instances/'+selected+'/activate',{method:'POST',body:JSON.stringify({version:instance.version,release_id:latest.id,business_ids:enabled,confirm_workflow_scope:true})});setInstances(rows=>rows.map(x=>x.id===result.id?result:x));setNotice('所选业务流程已启用，可发起正常任务；持续自动触发仍须在下方按业务预览并明确授权。');});}
 if(sessionScope!==scopeKey)return <main className="runtime-review"><h1>检查与生成</h1><p>{error||'正在核对当前登录账号和工作区…'}</p><Btn disabled={busy} onClick={()=>act(async()=>{await identityFor({...current.current});setSessionScope(scopeKey);refreshJournals();await load();})}>重新核对登录状态</Btn></main>;
 const legacyOpen=!industryFirst||!!selected||!!pendingJournals.length||!!journalError||!!error;
 return <main className="runtime-review">
 {industryFirst?<PublishedApps key={scopeKey} {...{apps,industry,reviewed,Btn}} onEdit={editStep} admin={account.role==='admin'&&currentRole==='admin'} disabled={busy}/>:
  <div className="page-heading"><h1>检查与生成</h1><Btn onClick={()=>editStep(1)}>返回核对业务流程</Btn></div>}
 {(!industryFirst||instances.length>0||selected||ownJournals.length>0||journalError||error||notice)&&
 <details className="setup-fold" open={legacyOpen}><summary>通用实例（{instances.length}）{pendingJournals.length?' · 有待恢复的请求':''}</summary>
 {error&&<p className="error" role="alert">{error}<Btn disabled={busy} onClick={()=>act(load)}>重新读取记录</Btn></p>}{notice&&<p role="status">{notice}</p>}
 {(!industryFirst||instance)&&<section className="setup-launch">
  <div><strong>{instance?.name||workspace.instanceProfile?.name||'新建业务实例'}</strong>
   <p>{instance?.active_release_id?'当前版本 · '+(instance.enabled_business_ids||[]).length+' 项已启用业务':'配置草案 · '+businessNames(workspace).length+' 项业务'}{instance?.status==='paused'?' · 已暂停接收新任务':''}</p></div>
  {instance?.active_release_id&&<Btn primary disabled={busy} onClick={()=>openBusinessWorkspace()}>进入业务工作区</Btn>}
 </section>}
 {(!industryFirst||!!instance)&&<>
 <details className="setup-fold" open={!!objectIssue}><summary>业务对象及字段（{objects.length}）{objectIssue?' · 需处理':''}</summary>
 <section className="local-model-card"><h2>业务对象及字段</h2><p>对象类型来自资料理解的候选，可按实际业务修改。字段是业务内容，系统自动安排校验和保存；你无需配置数据库。</p>
 {objectIssue&&<p className="error" role="alert">{objectIssue}</p>}
 {!objectIssue&&!objects.length&&<p>尚无对象定义，可补充资料让智能体理解，或直接登记业务对象类型。</p>}
 {objects.map((obj,i)=>{const locked=protectedObjectDefinition(obj,origins[obj.name]),disabled=busy||!canEdit||locked;return <article className="media-form" key={i}>
  <div className="local-model-fields"><Field label={'对象类型 '+(i+1)}><input aria-label={'对象类型 '+(i+1)} disabled={disabled} value={obj.name} onChange={e=>changeType(i,'name',e.target.value)}/></Field><Btn disabled={disabled} onClick={()=>removeObject(i)}>移除此对象类型</Btn></div>
  <ObjectIdentitySummary object={obj}/><ObjectOriginSummary object={obj} origin={origins[obj.name]}/>
  {locked&&<><p>本页保留已采用结构的原始名称、单位和身份说明，修改需重新核对来源。</p>{!origins[obj.name]&&<p className="error" role="alert">尚未读到此对象的采用来源，不能按人工定义绕过；请返回业务结构核对。</p>}<Btn disabled={busy} onClick={()=>editStep(1)}>返回核对对象结构</Btn></>}
  {!origins[obj.name]&&!locked&&<p>当前类型按人工定义。如对象已改名，原建议保留在配置历史；新类型不继承原建议关联。</p>}
  {origins[obj.name]&&canEdit&&!locked&&<><Btn disabled={busy} onClick={()=>setUnlink({name:obj.name,signature:JSON.stringify(origins[obj.name])})}>按人工定义保存，解除建议关联</Btn>{unlink?.name===obj.name&&<div role="group" aria-label={'确认解除建议关联：'+obj.name}><p>仅解除当前对象“{obj.name}”与建议的关联，字段保持当前人工定义。原分析、原引用和配置历史保留；之后不再把建议来源作为当前定义的依据。</p><Btn primary disabled={busy} onClick={unlinkOrigin}>确认按人工定义保存</Btn><Btn disabled={busy} onClick={()=>setUnlink(null)}>保留建议关联</Btn></div>}</>}
  {obj.fields.map((f,j)=><div className="local-model-fields" key={j}><Field label={'字段名称 '+(i+1)+'-'+(j+1)}><input aria-label={'字段名称 '+(i+1)+'-'+(j+1)} disabled={disabled} value={f.label} onChange={e=>changeField(i,j,'label',e.target.value)}/></Field><Field label={'字段类型 '+(i+1)+'-'+(j+1)}><select aria-label={'字段类型 '+(i+1)+'-'+(j+1)} disabled={disabled} value={f.kind} onChange={e=>changeField(i,j,'kind',e.target.value)}>{kinds.map(k=><option key={k}>{k}</option>)}</select></Field>{numericObjectField(f.kind)&&<Field label={'单位 '+(i+1)+'-'+(j+1)}><input aria-label={'单位 '+(i+1)+'-'+(j+1)} disabled={disabled} value={f.unit??''} maxLength={40} placeholder="未明确时留空" onChange={e=>changeField(i,j,'unit',e.target.value)}/></Field>}<label><input type="checkbox" disabled={disabled} checked={f.required} onChange={e=>changeField(i,j,'required',e.target.checked)}/>必填</label><Btn disabled={disabled} onClick={()=>changeType(i,'fields',obj.fields.filter((_,n)=>n!==j))}>移除字段</Btn></div>)}
  <Btn disabled={disabled} onClick={()=>changeType(i,'fields',[...obj.fields,{label:'',kind:'文本',required:false,unit:null}])}>添加业务字段</Btn>
 </article>;})}

 <p>仅数值和整数字段可声明单位；未明确时留空，单位不会自动换算。</p><Btn disabled={busy||!canEdit||!!objectIssue} onClick={()=>changeObjects([...objects,starter('')])}>添加对象类型</Btn></section>
 <RelationTypesEditor workspace={workspace} objects={objects} onCommit={onCommit} disabled={busy||!canEdit} Btn={Btn} Field={Field} Citation={CitationView}/>
 </details>
 <details className="setup-fold" open={roles.some(role=>!bindings[role])}><summary>关联实际负责人 · {roles.filter(role=>bindings[role]).length} / {roles.length} 个岗位</summary>
 <section className="local-model-card"><h2>关联实际负责人</h2><p>将流程中的角色关联到当前工作区有执行权限的账号；此操作不会授予账号新的系统权限。</p>{!roles.length?<p>当前流程没有人工核对角色。</p>:roles.map(role=><Field label={role} key={role}><select aria-label={'负责人 '+role} disabled={busy||!canEdit} value={bindings[role]||''} onChange={e=>onCommit({...workspace,instanceRoleBindings:{...bindings,[role]:e.target.value}})}><option value="">请选择已有账号</option>{members.map(m=><option value={m.id} key={m.id}>{m.name} · {m.role==='admin'?'管理员':'执行人员'}</option>)}</select></Field>)}</section>
 </details>
 </>}
 <section className="local-model-card">
 <Field label="选择通用实例"><select aria-label="选择业务实例" disabled={busy} value={selected} onChange={e=>act(()=>choose(e.target.value))}><option value="">{industryFirst?'选择已有实例':'创建独立实例（不复用已有实例）'}</option>{instances.map(i=><option value={i.id} key={i.id}>{instanceLabel(i)}</option>)}</select></Field>
 {(!industryFirst||!!instance)&&<Btn primary disabled={busy} onClick={check}>检查当前配置</Btn>}
 {journalError&&<p className="error" role="alert">{journalError} 请保留浏览器记录，暂不能发起生成。</p>}
 {ownJournals.length>0&&<div className="media-form" aria-label="生成请求恢复"><h3>生成记录与恢复</h3><p>原请求固定当时的配置版本和实例选择。修改草稿或切换实例不会更改原请求；你的业务输入继续由原草稿保存。</p>
  {pendingJournals.concat(ownJournals.filter(row=>row.value.status==='saved').slice(0,3)).map(row=><article key={row.value.body.request_id}>
   <strong>{row.value.body.generation_intent==='new_instance'?'创建独立实例':'为所选实例生成版本'} · {row.value.selection.name||'未命名实例'}</strong>
   <p>配置第 {row.value.preview.revision} 版 · {row.value.status==='saved'?'已保存并读回核对':row.value.status==='confirmed'?'服务器已返回保存回执，等待读回核对':'等待核对服务器回执'} · {new Date(row.value.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}</p>
   {row.value.release&&<ObjectVersionSummary snapshot={row.value.release.snapshot}/>}
   {row.value.release&&<details><summary>核对保存的第 {row.value.release.release_number} 版摘要</summary><p>{row.value.release.snapshot.profile?.name||row.value.selection.name} · {row.value.release.snapshot.businesses.length} 项业务 · {row.value.release.status==='prepared'?'已生成':'配置草稿'}；此摘要固定于原请求，不改变当前启用选择。</p>{row.value.release.snapshot.businesses.map(b=><p key={b.id}>{b.name} · {b.available?'可启用确认流程':'执行条件未齐全'}</p>)}<PublicObservationSummary snapshot={row.value.release.snapshot} historical/></details>}
   {row.value.status==='confirmed'&&<p>保存回执和结果已保留。重新核对将读取原版本，不会再次提交或创建实例。</p>}
   <Btn disabled={busy} onClick={()=>act(()=>recoverGeneration(row,row.value.status==='pending'))}>{row.value.status==='saved'?'查看已保存结果':row.value.status==='confirmed'?'读回已保存版本':'核对并恢复原生成请求'}</Btn>
  </article>)}
  {pendingJournals.length>0&&<label><input type="checkbox" aria-label="保留原请求并允许另一次生成" disabled={busy} checked={allowAnother} onChange={e=>setAllowAnother(e.target.checked)}/>保留上述原请求，按当前检查结果另外发起一次生成；若原请求已保存，新建会得到另一个独立实例</label>}
 </div>}
 {preview&&(!industryFirst||!!instance)&&<ObjectVersionSummary snapshot={preview}/>}
 {preview&&(!industryFirst||!!instance)&&<>{preview.general_issues.map((x,i)=><p className="error" key={i}>{x}</p>)}{preview.businesses.map(b=><article className="media-form" key={b.id}><h3>{b.name} · {b.available?'可启用确认流程':'需补齐执行条件'}</h3>{b.issues.map((x,i)=><p key={i}>{x}</p>)}<CandidateObservationScopeSummary scope={b.candidate_observation_scope}/>{!b.available&&<Btn onClick={()=>editStep(1)}>核对该业务流程</Btn>}</article>)}<h3>此次固定的关系类型</h3><RelationTypeSummary types={preview.relation_definitions} origins={preview.relation_origins||{}} Citation={CitationView}/><SensorSourceSummary snapshot={preview}/><PublicObservationSummary snapshot={preview}/><Btn disabled={busy} onClick={editSensorSources}>返回资源页修改来源</Btn><details open={!Object.hasOwn(preview,'data_requirements')}><summary>保存与治理规则</summary>{preview.data_plan.map(x=><p key={x.name}><strong>{x.name}：</strong>{x.details}</p>)}</details><DataRequirementsSummary snapshot={preview}/><p>专业小模型默认本地；Qwen、DeepSeek通用语言模型使用公有云。此处生成版本不发送原件或媒体。</p><label><input type="checkbox" aria-label="确认当前业务配置生成版本" checked={consent} onChange={e=>setConsent(e.target.checked)}/>我已核对当前对象、关系类型、流程、负责人、来源和缺口，保存为实例版本</label><p role="note">{selected?'本次将为“'+(instance?.name||'所选实例')+'”生成版本，保留该实例已有对象与任务。':'本次将创建独立实例。即使配置相同，也会有独立的实例与业务数据空间；不复制原实例的对象、任务、记忆或设备授权。'}</p><div className="actions"><Btn primary disabled={busy||!consent||account.role!=='admin'||currentRole!=='admin'||!!journalError||pendingJournals.length>0&&!allowAnother} onClick={generate}>保存生成版本</Btn></div></>}
 </section>
 {(!industryFirst||!!instance)&&<section className="local-model-card"><h2>已保存实例与版本</h2><p>{instance?'当前实例：'+instanceLabel(instance):'请在此次生成目标中选择实例，以查看已保存版本。'}</p>{latest&&<><h3>第 {latest.release_number} 版 · {latest.status==='prepared'?'已生成':'配置草稿'}</h3>{activeRelease&&<div aria-label="当前启用版本来源"><h3>当前启用第 {activeRelease.release_number} 版</h3><PublicObservationSummary snapshot={activeRelease.snapshot} historical/></div>}<p>已有任务继续固定原版本。此处更换版本不会覆盖原任务或迁移旧对象。</p>{latest.snapshot.businesses.map(b=><label className="media-channel-choice" key={b.id}><input type="checkbox" aria-label={'\u542f\u7528\u4e1a\u52a1 '+b.name} checked={enabled.includes(b.id)} disabled={!b.available} onChange={e=>setEnabled(e.target.checked?[...enabled,b.id]:enabled.filter(x=>x!==b.id))}/><span>{b.name} · {b.available?'可启用确认流程':'执行条件未齐全'}</span></label>)}<div className="actions"><Btn primary disabled={busy||!enabled.length||latest.status!=='prepared'||account.role!=='admin'} onClick={activate}>启用所选业务流程</Btn>{instance?.status==='partially_active'&&<Btn disabled={busy||account.role!=='admin'} onClick={()=>act(async()=>{requireAutomationSafe();await json('/instances/'+instance.id+'/pause',{method:'POST',body:JSON.stringify({version:instance.version})});await load();})}>暂停接收新任务</Btn>}</div><details><summary>查看全部生成版本（{releases.length}）</summary>{releases.map(r=><details key={r.id}><summary>第 {r.release_number} 版 · {new Date(r.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} · {r.status==='prepared'?'已生成':'草稿'} · {r.snapshot.businesses.length} 项业务</summary><RelationTypeSummary types={r.snapshot.relation_definitions} origins={r.snapshot.relation_origins||{}} Citation={CitationView}/><SensorSourceSummary snapshot={r.snapshot} historical/><PublicObservationSummary snapshot={r.snapshot} historical/><DataRequirementsSummary snapshot={r.snapshot} historical/></details>)}</details></>}
 </section>}
 {instance?.active_release_id&&<section className="local-model-card" aria-label="已启用业务的持续自动入口"><h2>已启用业务的实际自动处理</h2><p>业务流程可发起任务，与持续自动触发分别授权。这里固定读取当前实际启用版本；新生成但尚未启用的版本不替换旧入口。暂停未来触发也不取消已建立任务。</p>{instance.status!=='partially_active'&&<p role="note">此实例当前已暂停或尚不能接收新任务，旧授权与原申请仍可查看和核对；不据此新增自动启动。</p>}{activeRelease?activeRelease.snapshot.businesses.filter(b=>instance.enabled_business_ids?.includes(b.id)).map(b=>{const key=scopeKey+':'+instance.id+':'+activeRelease.id+':'+b.id;return <article className="media-form" key={key}><h3>{b.name}</h3><AutomationRuntimeEntry account={{...account,role:currentRole}} instanceId={instance.id} releaseId={activeRelease.id} businessId={b.id} businessLabel={b.name} Btn={Btn} Field={Field} currentAvailable={()=>current.current.scopeKey===scopeKey&&current.current.selected===instance.id&&!automationState.current.busy&&!generating.current&&instance.status==='partially_active'&&automationSafe(key)} onRegisterGuard={(fn,previous)=>registerAutomation(key,fn,previous)} onOpenTask={(taskId,check)=>openBusinessWorkspace(taskId,check)} onIdentityInvalid={hideAutomationIdentity}/></article>;}):<p role="alert">当前实际启用版本摘要尚未读回，不能拿最新生成版本代替。请重新读取实例记录后核对。</p>}</section>}
 {instance?.active_release_id&&(recoveryIndex.error||oldAutomationScopes.length>0)&&<section className="local-model-card" aria-label="先前业务自动处理记录恢复"><h2>先前业务的原申请与准备稿</h2><p>当前启用清单变化不会删除原申请、旧授权或人稿。这里按本账号原范围恢复，不赋予新业务或来源权限。</p>{recoveryIndex.error&&<p role="alert">{recoveryIndex.error} 本机索引未核对成功，暂不能按空记录离开。</p>}<Btn onClick={()=>setAutomationRecoveryReads(x=>x+1)}>重新核对本机自动处理恢复索引</Btn>{oldAutomationScopes.map((row,i)=>{const key=scopeKey+':'+instance.id+':recovery:'+row.business_id;return <article className="media-form" key={key}><p>先前业务记录 {i+1}{row.unresolved?' · 原启停申请尚未结清，需按原编号核对':' · 本机准备稿已保留，可明确打开核对'}</p><Btn onClick={()=>openOldAutomation(key)}>恢复这份先前业务记录</Btn>{automationRecoveryOpen===key&&<><AutomationRuntimePanel readOnlyRecovery account={{...account,role:currentRole}} instanceId={instance.id} releaseId={row.release_id} businessId={row.business_id} businessLabel="先前业务的原范围" onLocalStateChange={()=>setAutomationRecoveryReads(x=>x+1)} Btn={Btn} Field={Field} currentAvailable={()=>false} onRegisterGuard={(fn,previous)=>registerAutomation(key,fn,previous)} onOpenTask={(taskId,check)=>openBusinessWorkspace(taskId,check)} onIdentityInvalid={hideAutomationIdentity}/><Btn onClick={()=>{try{const guard=automationGuards.current.get(key);if(guard&&guard()!==true)throw Error('原申请或准备稿尚待可靠保留，先前业务恢复仍保持打开。');setAutomationRecoveryOpen(null);}catch(e){setError(e.message);}}}>收起先前业务记录，保留人稿</Btn></>}</article>;})}</section>}
 </details>}
 <footer className="runtime-actions"><Btn onClick={()=>editStep(3)}>返回自动化范围</Btn>
 {industryFirst&&reviewed.length>0&&<Btn onClick={()=>editStep(1)}>核对业务流程</Btn>}</footer></main>;
}
