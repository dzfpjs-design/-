import MaterialScenarios from './MaterialScenarios';
import {ReportSourceReview,ReportConfigurationRecoveries} from './ReportConfigurationHandoff';
import {FullSemanticConfigurationView,FullSemanticHandoffRecoveries} from './FullSemanticHandoff';
import {FullSemanticReplacementRecoveries} from './FullSemanticReplacement';
import ReportDraftMaterialAction from './ReportDraftMaterialAction'; import RegionBindingEvidence from './RegionBindingEvidence';
import PlanningToolConfig from './PlanningToolConfig';
import WorkflowAbilityConfig from './WorkflowAbilityConfig';
import React,{useState,useEffect,useRef,useCallback} from 'react';
import ReportBusinessCandidates from './ReportBusinessCandidates';
import DraftContentReview, {draftContentSignature} from './DraftContentReview';
import {sameSignature} from './content-signature';
import BusinessListDialog from './BusinessListDialog';
import {businessNames} from './business-schema.js';
import {emptyFlow,flowFor,scenarioSections,flowProblems,flowConfirmed,flowSignature,fullSemanticSignatureContext,saveFlow,reorderStep,appendFlowStep,removeStep,setupSuggestion,setMaterialArchived,materialConfirmationIssue} from './setup-schema.js';
import {putMaterial,readMaterial,materialURL} from './material-store.js';
import {withoutSecrets} from './catalog.js';
import {savedMaterialUpload,materialUploadCounts} from './setup-object-proposals.mjs';
import {appendServerMaterials} from './material-list-merge.mjs';
import {retireFlowBasis} from './flow-basis-integrity.mjs';
import AuthoredWorkflowDesignerV243 from './AuthoredWorkflowDesignerV243';
import {checkedAuthoredConfigurationResult,checkedImageReadback,canonical as authoredCanonical} from './authored-image-workflow-v243-protocol.mjs';
import {checkedDecisionConfigurationResult,checkedDecisionReadback} from './authored-decision-workflow-v286-protocol.mjs';
import {checkedGoalDataConfigurationResult,checkedGoalDataReadback} from './authored-goal-data-workflow-v288-protocol.mjs';
import {typedRequestJSON} from './typed-numbers-v132.mjs';
import './setup.css';
import './setup-flow-review.css';
import HandlingPreview from './HandlingPreview';
import {SOURCE_REVIEW_INSTRUCTION} from './source-review-instruction.mjs';
function routeSummary(steps,index){
  const step=steps[index],next=steps[index+1],target=step.nextId||'auto';
  const destination=id=>id==='end'?'结束流程':id==='auto'?(next?next.name||'下一步':'结束流程'):
    steps.find(s=>s.id===id)?.name||'待选择';
  if(step.condition?.trim())return step.condition+' → '+destination(target)+'，否则 → '+destination(step.elseId||'end');
  if(target==='end'&&next)return '此步后结束';
  if(target!=='end'&&target!=='auto'&&target!==next?.id)return '转到 '+destination(target);
  return '';
}

// A branch can deliberately jump over rows. Show a disconnected node instead
// of drawing a continuous path that would never appear in the work area.
function reachableFromStart(steps){
  const lookup=new Map(steps.map((step,index)=>[step.id,index]));
  const seen=new Set(),queue=steps.length?[0]:[];
  while(queue.length){
    const index=queue.pop(),step=steps[index];
    if(!step||seen.has(step.id))continue;
    seen.add(step.id);
    if(!step.nextId||step.nextId==='auto')queue.push(index+1);
    else if(lookup.has(step.nextId))queue.push(lookup.get(step.nextId));
    if(step.condition?.trim()&&lookup.has(step.elseId))queue.push(lookup.get(step.elseId));
  }
  return seen;
}

function shortBasis(item){
  if(item.candidateUnresolvedSources?.length)return '有原文待核对';
  if(item.citations?.length)return item.citations.length+' 处原文';
  if(item.citation?.trim())return '人工填写';
  if(item.inferenceReason)return '智能体建议';
  if(item.basisHistory?.length)return '有历史依据';
  return '';
}

export default function SetupStudio({runtime=false,onIndustry,onApplyScenarios,onUnderstand,onVoice,onOCR,onOpenReportSource,onOpenFullSemanticReport,onReportDraft,onFullReading,onLegacyFullReading,prepareReportSource,onReportSourceAdopt,onContentReviewAdopt,prepareSemanticMutation,readCurrentSemanticConfiguration,account,canonicalMaterials,materialStatusRead,onRefreshMaterials,authoredWorkflowAPI,onAuthoredAdopted,authoredConfigurationSaved=false,onRegisterCapture,memoryDrafts,onSettleMemory,step,workspace,onCommit,onSave,onGo,onRegisterGuard,Icon,Btn,Field,Dialog}){
 const [handlingScope,setHandlingScope]=useState(null);
 const [authoredOpen,setAuthoredOpen]=useState(false),ownedAuthoredReadback=useRef(null);
 const [reportChecks,setReportChecks]=useState({}),[reportRecoveryVersion,setReportRecoveryVersion]=useState(0),[fullReviewRequest,setFullReviewRequest]=useState(null);
 const canManage=!runtime||['admin','operator'].includes(account?.role);
 const [draft,setDraft]=useState(workspace),[business,setBusiness]=useState(()=>{const n=businessNames(workspace),q=new URLSearchParams(location.search).get('business');return n.includes(q)?q:n[0]||'';}),[selected,setSelected]=useState(null),[modal,setModal]=useState(()=>runtime&&new URLSearchParams(location.search).get('business_list_edit')==='1'?'businesses':null),[error,setError]=useState(''),[notice,setNotice]=useState(''),[input,setInput]=useState(()=>workspace.setupNotes?.[new URLSearchParams(location.search).get('business')||businessNames(workspace)[0]]||''),[proposal,setProposal]=useState(null),[files,setFiles]=useState([]),[busy,setBusy]=useState(false),[preview,setPreview]=useState(null),[archived,setArchived]=useState(false);
 const fullReviewSeq=useRef(0),fileInput=useRef(null),busyRef=useRef(false),undoRef=useRef(null),live=useRef(draft),cancelToken=useRef(0),downloadURLs=useRef([]),unsubmitted=useRef(new Map()),commitContext=useRef(null),quoteGuard=useRef(null),fullSourceGuard=useRef(null),authoredGuard=useRef(null),commitScope=JSON.stringify([runtime,account?.user_id||account?.username||'',account?.workspace_id||'']);live.current=draft;commitContext.current={scope:commitScope,canManage,onCommit};const names=businessNames(draft),flow=flowFor(draft,business),node=flow.steps.find(s=>s.id===selected)||flow.steps[0],materials=(draft.materials||[]).filter(m=>!!m.archived===archived),profile=draft.instanceProfile||{};
 const draftScope=useRef(commitScope),transitionGuard=useRef(null);
 if(draftScope.current!==commitScope&&!transitionGuard.current)transitionGuard.current=[authoredGuard.current,fullSourceGuard.current,quoteGuard.current].filter(Boolean);
 const registerAuthoredGuard=useCallback((fn,previous)=>{if(fn||!previous||authoredGuard.current===previous)authoredGuard.current=fn;},[]);
 useEffect(()=>{if(transitionGuard.current&&draftScope.current===commitScope){transitionGuard.current=null;setError('');return;}const pending=unsubmitted.current.get(commitScope),marker=ownedAuthoredReadback.current,owned=marker&&marker.scope===commitScope&&marker.actor===account?.user_id&&marker.workspace===account?.workspace_id&&marker.business===business&&authoredCanonical(workspace.authoredWorkflowGraphs?.[business]||null)===authoredCanonical(marker.origin);if(!owned&&transitionGuard.current?.some(guard=>!guard())){setError('原编辑尚未妥善保存，请返回原账号核对。');return;}if(!owned&&!allowQuoteLeave())return;transitionGuard.current=null;draftScope.current=commitScope;setDraft(pending?.value||workspace);if(owned)ownedAuthoredReadback.current=null;},[workspace,commitScope]);
 useEffect(()=>{if(runtime&&draftScope.current===commitScope)setDraft(previous=>appendServerMaterials(previous,canonicalMaterials));},[runtime,canonicalMaterials,workspace,commitScope]);
 async function acceptAuthoredReadback(result){const decision=result?.schema==='authored-decision-workflow-adoption-result-v286',goalData=result?.schema==='authored-goal-data-workflow-adoption-result-v288';if(goalData)checkedGoalDataConfigurationResult(result);else if(decision)checkedDecisionConfigurationResult(result);else checkedAuthoredConfigurationResult(result);if(result.business_name!==business)throw Error('人工采用结果属于另一业务，原成功回执保留，未替换当前稿。');const marker={scope:commitScope,actor:account.user_id,workspace:account.workspace_id,business,origin:result.origin};ownedAuthoredReadback.current=marker;try{const confirmed=await onAuthoredAdopted?.(result);if(goalData||decision||result.schema==='authored-image-workflow-adoption-result-v243'){if(commitContext.current.scope!==marker.scope)throw Error('账号或工作区已变化，原采用回执保留。');(goalData?checkedGoalDataReadback:decision?checkedDecisionReadback:checkedImageReadback)(confirmed,result,{actor_id:marker.actor,workspace_id:marker.workspace,business_name:marker.business});}return confirmed;}catch(error){if(ownedAuthoredReadback.current===marker)ownedAuthoredReadback.current=null;throw error;}}
 useEffect(()=>{onRegisterGuard?.(()=>{const current=commitContext.current;if(current.scope!==commitScope||!allowQuoteLeave())return false;const pending=unsubmitted.current.get(commitScope);if(!current.canManage){if(pending){setError('当前账号只读，尚未提交的填写内容仍保留；恢复编辑权限并保存后再离开。');return false;}return true;}if(busyRef.current){setError('文件还在保存，请等待结束或取消剩余文件后再离开。');return false;}if(!pending)return true;return commit(pending.value);});return()=>onRegisterGuard?.(null);},[commitScope,onRegisterGuard]);
 useEffect(()=>()=>{cancelToken.current++;downloadURLs.current.forEach(u=>URL.revokeObjectURL(u));},[]);
 useEffect(()=>{if(!names.includes(business)){if(!allowQuoteLeave())return;setBusiness(names[0]||'');setSelected(null);}},[JSON.stringify(names)]);
 function allowQuoteLeave(){if(authoredGuard.current&&!authoredGuard.current()){setError('运行期资料前置选项或原请求尚未可靠保存，请先在下方核对。');return false;}if(fullSourceGuard.current&&!fullSourceGuard.current()){setError('本页原文核对输入尚未可靠保存，请先重试本机保存后再离开。');return false;}if(quoteGuard.current&&!quoteGuard.current()){setError('引文位置调整尚未可靠保存，当前稿保留；请先重试本机保存后再离开。');return false;}return true;} function registerQuoteGuard(guard){quoteGuard.current=guard;} function registerFullSourceGuard(guard){fullSourceGuard.current=guard;} function reportMaterial(material){const current=canonicalMaterials?.find(row=>row.id===material.id),latest=current&&!(material.version>current.version)?current:material;return {...latest,archived:!!material.archived||!!latest.archived};}
 function commit(next,message='草稿已保存到当前浏览器。'){const current=commitContext.current;if(current.scope!==commitScope)return false;if(!current.canManage){setError('当前账号只读，可查看资料和配置。');return false;}if(!allowQuoteLeave())return false;try{if(Object.hasOwn(live.current,'fullSemanticDesigns')){if(JSON.stringify(next.fullSemanticDesigns)!==JSON.stringify(live.current.fullSemanticDesigns))throw Error('已加入的完整设计不能在旧配置表单中删除或改写，原设计保留。');for(const d of live.current.fullSemanticDesigns)for(const b of d.business_bindings){if(!(next.businesses||[]).some(n=>(typeof n==='string'?n:n.name)===b.name))throw Error('完整设计业务当前只读，不能在业务清单中改名或移除，原设计保留。');fullSemanticSignatureContext(next,next.flows[b.name]);}}}catch(e){setError(e.message);return false;}const clean=withoutSecrets(next),pending={value:clean};unsubmitted.current.set(commitScope,pending);setDraft(clean);live.current=clean;let ok=false;try{ok=!!current.onCommit(clean);}catch{}if(ok&&unsubmitted.current.get(commitScope)===pending)unsubmitted.current.delete(commitScope);setError(ok?'':'保存未完成，填写内容仍保留。请重试保存。');if(ok)setNotice(runtime?'修改已记录，服务器保存进度见页面顶部。':message);return ok;}
 function updateProfile(field,value){commit({...draft,instanceProfile:{...profile,[field]:value}});}
 // Undo is local to this flow. Other draft edits (including the natural-language
 // input and newly merged server originals) must never be rolled back with it.
 function commitFlow(base,next,message){
  const ok=commit(next,message);
  if(ok)undoRef.current={commitScope,business,before:flowFor(base,business),after:typedRequestJSON(flowFor(live.current,business))};
  return ok;
 }
 const pendingUndo=undoRef.current;
 const canUndo=canManage&&pendingUndo?.commitScope===commitScope&&pendingUndo.business===business&&
   pendingUndo.after===typedRequestJSON(flow);
 function undoFlow(){
  if(!canUndo||typedRequestJSON(flowFor(live.current,business))!==pendingUndo.after)return;
  const base=live.current;
  if(commit({...base,flows:{...base.flows,[business]:pendingUndo.before}},'已撤销最近的流程修改并保存。'))undoRef.current=null;
 }
 function updateFlow(values,confirm=false){try{if(flow.fullSemanticSource){if(confirm)throw Error('完整设计仍待来源与执行条件核对，当前不能确认或启用业务。');const next={...flow,...values};fullSemanticSignatureContext({...draft,flows:{...draft.flows,[business]:next}},next);}return commitFlow(draft,saveFlow(draft,business,{...flow,...values},confirm,undefined,reportChecks[business],canonicalMaterials,materialStatusRead),confirm?'当前业务流程已确认，修改后需再次确认。':'流程草稿已保存。');}catch(e){setError(e.message);return false;}}
 function updateNode(values){updateFlow({steps:flow.steps.map(s=>s.id===node.id?{...s,...values}:s)});}
 function bindingReviewed(snapshot){try{const base=live.current,current=flowFor(base,business),step=current.steps.find(s=>s.id===snapshot?.id);if(!step||JSON.stringify(step)!==JSON.stringify(snapshot))throw Error('步骤在核对期间已变化，请重新核对当前能力配置。');const reviewed={...step};delete reviewed.bindingReview;return commitFlow(base,saveFlow(base,business,{...current,steps:current.steps.map(s=>s.id===step.id?reviewed:s)}));}catch(e){setError(e.message);return false;}}
 function removeIncompatibleBinding(snapshot,field){try{const base=live.current,current=flowFor(base,business),step=current.steps.find(s=>s.id===snapshot?.id);if(!step||JSON.stringify(step)!==JSON.stringify(snapshot)||!(field==='execution'&&step.agent==='人工确认'||field==='planning_tools'&&step.agent!=='人工确认'))throw Error('步骤或能力类型已变化，请重新核对。');const next={...step};delete next[field];return commitFlow(base,saveFlow(base,business,{...current,steps:current.steps.map(s=>s.id===step.id?next:s)}));}catch(e){setError(e.message);return false;}}
 function basisReferences(item){return (Array.isArray(item?.citations)?item.citations:[]).map((ref,index)=>{const material=draft.materials?.find(m=>m.id===ref.material_id);return <article className="setup-basis-reference" key={index}><strong>{material?.name||'原资料未找到'}</strong><blockquote>{ref.quote}</blockquote>{runtime&&Object.hasOwn(ref,'span_binding_id')&&<RegionBindingEvidence account={account} marker={flow.reportSource} citation={ref} Btn={Btn}/>}{material&&<Btn ghost icon="FileText" onClick={()=>openFile(material)}>{'查看引用原资料：'+material.name}</Btn>}</article>;});}
 function basisEvidence(item,scope){const label=scope==='business'?'业务整体':'本步骤',hasCurrent=!!item.citations?.length||!!item.inferenceReason,records=(Array.isArray(item.basisHistory)?item.basisHistory:[]).filter(row=>row&&typeof row==='object'&&!Array.isArray(row)),fieldLabels={name:'步骤名称',purpose:'步骤目的',agent:'负责智能体',role:'人工角色',output:'产出',condition:'条件',trigger:'业务启动'};return <section className="setup-basis" aria-label={label+'依据与建议说明'}><h3>{label}依据与建议说明</h3>{Array.isArray(item.candidateUnresolvedSources)&&item.candidateUnresolvedSources.length>0&&<div role="status"><h4>依据待核</h4>{item.candidateUnresolvedSources.map((ref,index)=><blockquote key={index}>{ref.quote||'原文待核对'}</blockquote>)}</div>}{item.basisKind==='manual'&&<p className="info">当前依据由人工修改。原建议保存在历史中，不证明当前填写内容。</p>}{item.citations?.length>0&&<><h4>当前原文引用</h4>{basisReferences(item)}</>}{item.inferenceReason&&<div><h4>建议说明</h4><p>以下为建议解释，需人工核对，不是原文证明。</p><blockquote>{item.inferenceReason}</blockquote></div>}{item.sourceId&&item.citation?.trim()&&<div><h4>待核依据</h4><p>以下为人工填写的资料位置或说明，需对照原件核对。</p><blockquote>{item.citation}</blockquote></div>}{!hasCurrent&&!(item.sourceId&&item.citation?.trim())&&<p className="muted">{scope==='business'?'暂无独立的业务整体原文引用或模型推断；各步骤依据单独核对。':'当前未绑定结构化原文引用。上方资料与说明按人工填写保存。'}</p>}{hasCurrent&&<Btn ghost disabled={!canManage} onClick={()=>scope==='business'?updateFlow(retireFlowBasis(item,'business')):updateNode(retireFlowBasis(item,'step'))}>{'将'+label+'建议依据转入历史'}</Btn>}{records.length>0&&<details className="setup-basis-history"><summary>{'修改前依据与原建议（'+records.length+'条）'}</summary><p>以下内容仅供回查，不证明当前值；原付费理解记录仍可从“理解资料与修改记录”回查。</p>{records.map((row,index)=><details key={index}><summary>{'修改前依据 '+(index+1)}</summary>{Object.entries(fieldLabels).filter(([key])=>typeof row.values?.[key]==='string'&&row.values[key]).map(([key,title])=><p key={key}><strong>{title}：</strong>{row.values[key]}</p>)}{row.sourceId&&<p>修改前资料：{draft.materials?.find(m=>m.id===row.sourceId)?.name||'原资料未找到'}</p>}{row.citation&&<p>修改前依据说明：{row.citation}</p>}{basisReferences(row)}{row.inferenceReason&&<><h4>修改前模型推断说明</h4><blockquote>{row.inferenceReason}</blockquote></>}</details>)}{item.basisHistoryOmitted>0&&<p>另有 {item.basisHistoryOmitted} 条较早修改记录未在当前配置展开；首条原建议保留，完整已保存版本可在配置历史回查。</p>}</details>}</section>;}
 function addNode(){const next={id:crypto.randomUUID(),name:'',purpose:'',agent:'业务智能体',role:'',output:'',sourceId:'',citation:'',nextId:'auto',condition:'',elseId:'end'};if(updateFlow(appendFlowStep(flow,next)))selectStep(next.id);}
 async function upload(items){if(!canManage){setError('当前账号只读，不能上传或更改资料。');return;}if(!Array.isArray(items))items=files;const token=++cancelToken.current;setBusy(true);busyRef.current=true;setError('');let next=live.current;const outcomes=[];for(const item of items){if(token!==cancelToken.current)break;setFiles([...outcomes,{...item,state:'正在保存原文件'},...items.slice(outcomes.length+1)]);try{const material=await putMaterial(item.file);next=live.current;const existing=(next.materials||[]).find(m=>m.hash===material.hash);if(existing){if(existing.archived)next=setMaterialArchived(next,existing.id,false);if(!commit(next,'原文件已保存，相同资料已复用。'))throw Error('原件保留，但资料清单未保存；请重试。');outcomes.push(savedMaterialUpload(item,'已保存 · 已有资料已复用'));continue;}next={...live.current,materials:[...(live.current.materials||[]),material]};if(!commit(next,'原文件与资料记录已保存到当前浏览器。'))throw Error('原件已保存，资料清单写入失败；请重试，不要关闭页面。');outcomes.push(savedMaterialUpload(item,'已保存原文件'));}catch(e){outcomes.push({...item,state:e.message,error:true});}setFiles([...outcomes,...items.slice(outcomes.length)]);}setFiles([...outcomes,...items.slice(outcomes.length).map(item=>({...item,state:'未保存 · 已取消'}))]);setBusy(false);busyRef.current=false;const counts=materialUploadCounts(outcomes,items.length);setNotice((token===cancelToken.current?'本次文件保存结束。':'已停止剩余文件，已保存资料保留。')+`已保存 ${counts.saved} 份；失败 ${counts.failed} 份；未处理 ${counts.unprocessed} 份。`+(counts.failed?'请查看失败原因，使用“重试失败文件”。':'')+(counts.unprocessed?'未处理文件可重新选择上传。':'')+(counts.saved?(runtime?'正文读取完成后，可从资料中提取业务。':'可根据已保存资料手工核对业务与流程。'):''));}
 function closeModal(){if(busy){cancelToken.current++;setNotice('停止后续文件；当前文件保存结束后可以离开。');return;}setModal(null);setError('');}
 async function openFile(m){setPreview({name:m.name,text:null,loading:true,id:m.id});setModal('preview');setError('');try{const result=await readMaterial(m.id);const asset=await materialURL(m.id);downloadURLs.current.push(asset.url);setPreview({...result,id:m.id,url:asset.url});}catch(e){setPreview({name:m.name,id:m.id,text:null});setError(e.message);}}
 function archiveFile(){if(!canManage)return;const m=preview;if(commit(setMaterialArchived(draft,m.id,!m.archived),'资料状态已保存；原件保留，可恢复。'))setModal(null);}
 function pickFiles(){if(!canManage)return;if(busyRef.current){setError('请等待当前文件保存结束，再添加资料。');return;}fileInput.current?.click();}
 function selectFiles(event){const items=Array.from(event.target.files||[]).map(file=>({file,name:file.name,state:'等待保存'}));event.target.value='';if(!items.length)return;setFiles(items);setError('');setModal('upload');upload(items);}
 useEffect(()=>{if(step===0&&(new URLSearchParams(location.search).get('section')==='materials'||new URLSearchParams(location.search).get('view')==='materials'))document.getElementById('intake-materials')?.scrollIntoView({block:'start'});},[step]);
 const flowLocked=!!flow.fullSemanticSource||!canManage;
 const reachable=step===1?reachableFromStart(flow.steps):null;
 const selectedIndex=node?flow.steps.indexOf(node):-1;
 const confirmed=step===1&&!!business&&flowConfirmed(draft,flow,canonicalMaterials,materialStatusRead);
 const flowIssues=step===1&&business?flowProblems(draft,flow,canonicalMaterials,materialStatusRead):[];
 const requiresReview=!!flow.reportSource&&(!reportChecks[business]?.valid||reportChecks[business]?.signature!==flowSignature(draft,flow));
 const confirmationBlocked=flowLocked||requiresReview||
   flowIssues.some(issue=>issue.includes('依据待核')||issue.startsWith('业务依据：'))||
   flow.steps.some(item=>materialConfirmationIssue(draft,item.sourceId,canonicalMaterials,materialStatusRead));
 const flowPane=useRef(null),detailPane=useRef(null),focusNewNode=useRef(false);
 function selectStep(id){
  if(id===selected)focusStep();
  else {focusNewNode.current=true;setSelected(id);}
 }
 function focusStep(){
  if(!node||!detailPane.current)return;
  focusNewNode.current=false;
  detailPane.current.scrollTop=0;
  if(window.matchMedia?.('(max-width: 760px)').matches){
    detailPane.current.focus({preventScroll:true});
    detailPane.current.scrollIntoView?.({block:'start'});
  }else{
    const active=flowPane.current?.querySelector('.setup-node.active');
    const card=active?.getBoundingClientRect(),pane=flowPane.current?.getBoundingClientRect();
    if(card&&pane&&(card.top<pane.top||card.bottom>pane.bottom))active.scrollIntoView?.({block:'nearest'});
  }
 }
 useEffect(()=>{if(focusNewNode.current)focusStep();},[business,selected,node]);
 function reviewLabel(name,item,done){
  if(item.fullSemanticSource)return '报告业务设计';
  if(runtime&&item.candidateKey){
   const saved=item.candidateContentReview;
   return saved?.business===name&&sameSignature(saved.signature,draftContentSignature(draft,item,name))?'草案已确认':'草案待确认';
  }
  return done?'流程已确认':'流程待确认';
 }
 function businessOption(name){
  const current=flowFor(draft,name),done=flowConfirmed(draft,current,canonicalMaterials,materialStatusRead);
  return <button type="button" key={name} aria-pressed={business===name}
    className={'category '+(business===name?'active':'')} onClick={()=>selectBusiness(name)}>
    <span>{name}<small className={done?'flow-checked':''}>
      {reviewLabel(name,current,done)}
    </small></span>
    <span className="flow-chevron" aria-hidden="true">›</span>
  </button>;
 }
 function selectBusiness(name){
  if(!allowQuoteLeave())return;
  setBusiness(name);setSelected(null);setError('');
  if(flowPane.current)flowPane.current.scrollTop=0;
  if(detailPane.current)detailPane.current.scrollTop=0;
  const q=new URLSearchParams(location.search);q.set('business',name);history.replaceState(null,'','?'+q.toString());
 }
 function next(){if(!allowQuoteLeave())return;if(!canManage){onGo(step+1);return;}if(step===0&&(!profile.name?.trim()||!profile.domain?.trim())){setError('请填写实例名称和业务领域，再继续核对业务与流程。资料可选，不需要重复上传。');return;}if(commit(draft))onGo(step+1);}
 useEffect(()=>{setInput(live.current.setupNotes?.[business]||'');},[business]);
 function askChange(){if(flow.fullSemanticSource){setError('已加入的完整设计核心只读。请查看保存的人工稿；替换设计需后续明确版本，当前不会调用模型改写。');return;}if(runtime&&onUnderstand){onUnderstand(input,'edit','new');return;}const p=setupSuggestion(input,draft,business);if(p.error){setError(p.error);return;}setProposal(p);setModal('suggestion');}
 function openFullReview(){if(!allowQuoteLeave())return;const source=flow.fullSemanticSource;if(!source?.handoff_id||!business)return;const q=new URLSearchParams(location.search);q.set('business',business);history.replaceState(null,'','?'+q.toString());setFullReviewRequest({businessName:business,handoffId:source.handoff_id,nonce:++fullReviewSeq.current});}
 if(draftScope.current!==commitScope)return <main className="setup-page"><p role="alert">原编辑尚未妥善保存，内容已保留。请返回原账号核对。</p></main>;
 return <main className={step===1?'setup-page flow-review-page':'setup-page'}>
 <div className="page-heading">
   <div><h1>{step===1?'核对业务与流程':'确定领域与资料'}</h1>
     {step===0&&<p>上传报告或直接说明业务，在同一页补充领域、目标和资料。</p>}
   </div>
   <div className="row">
     {step===1&&<>
       <Btn disabled={!canManage} onClick={()=>commit(draft)}>保存草稿</Btn>
       <Btn icon="Undo2" disabled={!canUndo} onClick={undoFlow}>撤销流程修改</Btn>
       <Btn disabled={!business||!flow.steps.length} onClick={()=>setHandlingScope({commitScope,business})}>预览办理界面</Btn>
     </>}
     {step===0&&<span className="badge">第 1 步 / 共 5 步</span>}
   </div>
 </div>
 {runtime&&step===1&&<ReportConfigurationRecoveries key={account.user_id+':'+account.workspace_id} account={account} onAdopt={onReportSourceAdopt} onSettled={()=>setReportRecoveryVersion(n=>n+1)} Btn={Btn}/>}
 {runtime&&step===1&&<FullSemanticHandoffRecoveries key={'full:'+account.user_id+':'+account.workspace_id+':'+account.role} account={account} onAdopt={onReportSourceAdopt} beforeAdopt={async()=>{if(!allowQuoteLeave())throw Error('本页来源核对输入尚未可靠保存，原加入回执保留。');await prepareReportSource();}} beforeRetry={()=>{if(!allowQuoteLeave()||unsubmitted.current.has(commitScope))throw Error('本页输入尚未保存，请先保全再核对原加入请求。');}} onSettled={()=>setReportRecoveryVersion(n=>n+1)} Btn={Btn}/>}
 {runtime&&step===1&&<FullSemanticReplacementRecoveries key={'full-replacement:'+account.user_id+':'+account.workspace_id+':'+account.role} account={account} onAdopt={onReportSourceAdopt} beforeAdopt={async()=>{if(!allowQuoteLeave())throw Error('本页来源核对输入尚未可靠保存，原替换回执保留。');await prepareReportSource();}} beforeRetry={()=>{if(!allowQuoteLeave()||unsubmitted.current.has(commitScope))throw Error('本页输入尚未保存，请先保全再核对原替换请求。');}} Btn={Btn}/>}
 {step===1&&<FullSemanticConfigurationView key={commitScope} account={account} configuration={draft} businessName={business} reviewRequest={fullReviewRequest} onOpenReport={onOpenFullSemanticReport} onReviewCopy={material=>onOCR?.(reportMaterial(material))} prepareMutation={runtime&&prepareSemanticMutation?async scope=>{if(!allowQuoteLeave())throw Error('本页输入尚未可靠保存，请先保全。');return prepareSemanticMutation(scope);}:undefined} readCurrentConfiguration={runtime&&readCurrentSemanticConfiguration?async(scope,settle)=>{if(!allowQuoteLeave())throw Error('本页输入尚未可靠保存，原采用回执保留。');return readCurrentSemanticConfiguration(scope,settle);}:undefined} onRegisterGuard={registerFullSourceGuard} Btn={Btn}/>}
 {step===0?<><input ref={fileInput} type="file" hidden multiple disabled={!canManage} accept=".pdf,.docx,.txt,.md,.csv,.json,.xlsx,.tif,.tiff,.geojson,.zip" onChange={selectFiles}/><div className="intake-grid"><div className="intake-main"><section className="intake-upload"><div className="intake-upload-intro"><Icon name="FileUp"/><div><h2>从一份报告开始</h2><p>初步设计报告、需求文档或软件设计文档，都可以作为业务配置的依据。</p></div></div><Btn primary icon="Upload" disabled={busy||!canManage} onClick={pickFiles}>上传资料</Btn><small>选中文件后自动保存原件，并在下方资料清单中管理；也可只用文字说明。</small></section><section className="intake-profile"><div className="section-title"><h2>说明你的业务</h2><Btn icon="Mic" onClick={()=>runtime&&onVoice?onVoice(step===0?'goal':'business_instruction',business):setModal('voice')}>语音输入</Btn></div><div className="intake-profile-fields"><Field label="实例名称"><input value={profile.name||''} onChange={e=>updateProfile('name',e.target.value)} placeholder="为这个业务三智能体起一个名称"/></Field><Field label="业务领域"><input value={profile.domain||''} onChange={e=>updateProfile('domain',e.target.value)} placeholder="例如林业、园区管理、设备运维"/></Field></div><Field label="主要目标与业务说明"><textarea rows={3} value={profile.goal||''} onChange={e=>updateProfile('goal',e.target.value)} placeholder="希望管理哪些对象、解决什么问题？可结合上传资料补充说明。"/></Field>{runtime&&(draft.voiceInputs||[]).some(r=>r.target==='goal')&&<div className="row"><small>语音核对依据已随配置保存，原音频与机器原文保留。</small><Btn onClick={()=>onVoice?.('goal',business,(draft.voiceInputs||[]).filter(r=>r.target==='goal').at(-1).audio_run_id)}>查看已用语音依据</Btn></div>}</section><section className="intake-materials" id="intake-materials"><div className="section-title"><h2>{archived?'已归档资料':'已添加资料（'+materials.length+'）'}</h2><div className="row"><Btn onClick={()=>setArchived(!archived)}>{archived?'返回在用资料':'查看已归档'}</Btn></div></div>{materials.length?materials.map(m=><article className="setup-material" key={m.id}><Icon name="FileText"/><div><h3>{m.name}</h3><small>{Math.ceil(m.size/1024)} KB · {runtime?'原文件已保存在服务器':'原文件已保存在当前浏览器'}</small><details className="intake-material-options"><summary>资料分类与说明（可选）</summary><Field label={'资料分类：'+m.name}><select disabled={!canManage} value={m.kind||'业务资料'} onChange={e=>commit({...draft,materials:draft.materials.map(x=>x.id===m.id?{...x,kind:e.target.value}:x)})}>{['业务资料','初步设计报告','需求文档','软件设计文档','制度规范','影像与地图','观测数据','其他资料'].map(x=><option key={x}>{x}</option>)}</select></Field><Field label={'资料说明：'+m.name}><input disabled={!canManage} value={m.note||''} onChange={e=>commit({...draft,materials:draft.materials.map(x=>x.id===m.id?{...x,note:e.target.value}:x)})} placeholder="说明哪些业务或章节需要重点核对"/></Field></details></div>{runtime&&onApplyScenarios&&<MaterialScenarios key={[account.workspace_id,account.user_id,m.id,reportMaterial(m).version].join(':')} material={reportMaterial(m)} workspace={draft} account={account} Btn={Btn} onApply={onApplyScenarios} onResume={()=>onGo(1)}/>}
{runtime&&onReportDraft&&/\.docx$/i.test(m.name)&&<details className="scenario-advanced"><summary>其他原文复核方式</summary><ReportDraftMaterialAction material={reportMaterial(m)} account={account} Btn={Btn} onOpen={onReportDraft} onOpenFullReading={onFullReading} onOpenLegacyFullReading={onLegacyFullReading}/></details>}<div className="setup-material-actions"><Btn onClick={()=>openFile(m)}>查看原资料</Btn>{runtime&&onOCR&&/\.(pdf|docx)$/i.test(m.name)&&<Btn onClick={()=>onOCR(m.id)}>识别与核对图片文字</Btn>}<Btn disabled={!canManage} onClick={()=>{setPreview(m);setModal('archive');}}>{m.archived?'恢复':'归档'}</Btn></div></article>):<div className="equipment-empty"><Icon name="Files"/><h3>{archived?'还没有归档资料':'尚未添加资料'}</h3><p>可先填写业务说明并继续，之后随时返回补充资料。</p></div>}</section></div><aside className="intake-guide"><h2>下一步核对业务与流程</h2><p>业务说明与资料共同用于确定业务清单、流程步骤和负责角色。</p><ol className="intake-journey"><li><strong>提供业务说明与资料</strong><span>{(draft.materials||[]).filter(m=>!m.archived).length} 份在用资料 · {profile.domain?.trim()?'已填写业务领域':'业务领域待填写'}</span></li><li><strong>理解内容，形成业务草案</strong><span>展示识别出的业务、流程与原文依据。</span></li><li><strong>你来核对、修改并确认</strong><span>继续到下一页，统一确认业务与流程。</span></li></ol><Btn icon="Sparkles" disabled={!(draft.materials||[]).some(m=>!m.archived)&&!profile.goal?.trim()} onClick={()=>runtime&&onUnderstand?onUnderstand(''):setModal('understand')}>理解资料与业务说明</Btn><p className="intake-service-note">{runtime?'核对云端发送内容后生成建议，先由你审核再应用；人工填写的流程保留版本。':'自动理解服务尚未接入。资料原件与填写内容会保存，可先手工核对业务流程。'}</p><hr/><h3>三个智能体如何协同</h3><p><strong>业务智能体</strong>理解目标、统筹业务与决策。</p><p><strong>多模感知智能体</strong>理解对象状态、报告异常并补充采集。</p><p><strong>数据管理智能体</strong>自动组织数据、检查质量并保留依据。</p></aside></div></>:<>
 <div className="setup-workbench">
   <aside className="setup-businesses">
     <div className="section-title"><h2>业务清单</h2>
       <Btn ghost icon="ListPlus" onClick={()=>{if(allowQuoteLeave())setModal('businesses');}}>修改业务清单</Btn>
     </div>
     {runtime&&<ReportBusinessCandidates key={commitScope} bundle={draft.businessCandidates} workspace={draft} liveWorkspace={()=>live.current} materials={canonicalMaterials} materialReadStatus={materialStatusRead} canManage={canManage} onCommit={next=>commit(next)} onSelectBusiness={name=>{setBusiness(name);setSelected(null);}} onRefreshMaterials={onRefreshMaterials} onOpenSource={openFile} account={account} prepareDraft={prepareReportSource} onAdopt={onReportSourceAdopt} Btn={Btn} Dialog={Dialog}/>}
     <div className="flow-business-options">
       {scenarioSections(draft).map((group,index)=>{
         if(!group.name||group.businesses.length===1&&group.businesses[0]===group.name)return group.businesses.map(businessOption);
         return <details className="flow-group" key={index+':'+group.name} open={group.businesses.includes(business)}>
           <summary>{group.name} <small>{group.businesses.length}</small></summary>
           <div>{group.businesses.map(businessOption)}</div>
         </details>;
       })}
       {!names.length&&<p className="muted">尚未确定业务</p>}
     </div>
   </aside>
   <section className="setup-flow" ref={flowPane} id="business-flow-steps" tabIndex={-1} aria-label="当前业务流程">
     {business?<div key={business}>
       <div className="section-title">
         <h2>{business}</h2>
         <span className={'badge'+(confirmed?' success':'')}>{reviewLabel(business,flow,confirmed)}</span>
       </div>
       {flow.fullSemanticSource&&<div className="info"><p>报告设计在此只读。请核对原文、数据结构和执行流程；是否可生成并启用，以“检查与生成”中的服务器检查结果为准。修改报告设计需生成新版本。</p>{runtime&&prepareSemanticMutation&&readCurrentSemanticConfiguration&&<Btn onClick={openFullReview}>核对当前业务的来源与执行流程</Btn>}</div>}
       <div className="flow-scope">
         <Field label="业务何时启动"><input readOnly={flowLocked} value={flow.trigger||''} title={flow.trigger} onChange={e=>updateFlow({trigger:e.target.value})} placeholder="填写启动条件"/></Field>
         <Field label="业务最终产出"><input readOnly={flowLocked} value={flow.output||''} title={flow.output} onChange={e=>updateFlow({output:e.target.value})} placeholder="填写办理结果"/></Field>
       </div>
       <div className="setup-flow-nodes">
         {flow.steps.map((s,i)=>{
           const route=routeSummary(flow.steps,i);
           const active=node?.id===s.id;
           return <div className="setup-flow-node" key={s.id}>
             <button type="button" className={'setup-node '+(active?'active':'')} aria-pressed={active} aria-controls="business-step-detail"
               onClick={()=>selectStep(s.id)}>
               <span className="flow-number">{i+1}</span>
               <strong>{s.name||'新步骤 · 名称待填写'}</strong>
               <small>{s.agent==='人工确认'?(s.role?.trim()||'负责人待定'):s.agent}</small>
             </button>
             {!reachable.has(s.id)&&<p className="flow-warning">尚未接入流程，请在前置步骤中选择此步骤。</p>}
             {(route||i<flow.steps.length-1)&&<div className={'setup-step-arrow'+(route?' route-choice':'')}>
               {route||<span aria-hidden="true">↓</span>}
             </div>}
           </div>;
         })}
       </div>
       {!flow.steps.length&&<p className="muted">添加第一个步骤，设置负责人和产出。</p>}
       <div className="row flow-add-row">
         <Btn icon="Plus" disabled={flowLocked} onClick={addNode}>添加步骤</Btn>
         {draft.flowRecovery?.[business]&&<Btn icon="Undo2" onClick={()=>{const old=draft.flowRecovery[business];const recovery={...draft.flowRecovery};delete recovery[business];if(commit({...saveFlow(draft,business,old),flowRecovery:recovery},'已恢复移除前的流程，请重新确认。'))setSelected(null);}}>恢复移除前的流程</Btn>}
       </div>
       {runtime&&flow.reportSource&&<ReportSourceReview key={[business,flow.reportSource.handoff_id].join(':')} account={account} business={business} flow={flow} refreshToken={reportRecoveryVersion} signature={flowSignature(draft,flow)} prepareDraft={prepareReportSource} onAdopt={onReportSourceAdopt} onOpenSource={onOpenReportSource} onRegisterGuard={registerQuoteGuard} onRegisterCapture={onRegisterCapture} memoryDrafts={memoryDrafts} onSettleMemory={onSettleMemory} onState={proof=>setReportChecks(old=>({...old,[business]:proof}))} Btn={Btn}/>}
     </div>:<div className="equipment-empty"><h3>先确定业务清单</h3>
       <Btn primary disabled={!canManage} onClick={()=>setModal('businesses')}>添加业务</Btn>
     </div>}
   </section>
   <section className="setup-step-detail" ref={detailPane} tabIndex={-1} id="business-step-detail" aria-label="步骤说明与依据">
     <div className="section-title">
       <h2>步骤说明与依据</h2>
       <button className="flow-return" type="button" onClick={()=>{flowPane.current?.querySelector('.setup-node.active')?.focus({preventScroll:true});flowPane.current?.scrollIntoView({block:'start'});}}>返回流程</button>
     </div>
     {node?<div key={business+':'+node.id}>
       <div className="row flow-move">
         <strong>步骤 {selectedIndex+1}</strong>
         <Btn ghost aria-label={'上移步骤 '+(selectedIndex+1)} disabled={flowLocked||selectedIndex===0} onClick={()=>updateFlow(reorderStep(flow,node.id,-1))}>上移</Btn>
         <Btn ghost aria-label={'下移步骤 '+(selectedIndex+1)} disabled={flowLocked||selectedIndex===flow.steps.length-1} onClick={()=>updateFlow(reorderStep(flow,node.id,1))}>下移</Btn>
         <Btn ghost aria-label={'移除步骤 '+(selectedIndex+1)} disabled={flowLocked} onClick={()=>setModal('removeStep')}>移除</Btn>
       </div>
       <Field label="步骤名称"><input readOnly={flowLocked} value={node.name||''} onChange={e=>updateNode({name:e.target.value})}/></Field>
       <Field label="步骤目的"><textarea rows={2} readOnly={flowLocked} value={node.purpose||''} onChange={e=>updateNode({purpose:e.target.value})}/></Field>
       <Field label="负责角色"><select disabled={flowLocked} value={node.agent||''} onChange={e=>updateNode({agent:e.target.value,...(e.target.value!=='人工确认'?{planning_tools:[],photoRequired:false,independentReview:false}: {})})}>{['业务智能体','多模感知智能体','数据管理智能体','人工确认'].map(x=><option key={x}>{x}</option>)}</select></Field>{node.agent==='人工确认'&&<Field label="人工确认角色"><input readOnly={flowLocked} value={node.role||''} onChange={e=>updateNode({role:e.target.value})} placeholder="填写实际负责角色"/></Field>}
       {runtime&&flow.candidateKey&&node.agent==='人工确认'&&<div className="setup-step-checks">
         <label><input type="checkbox" disabled={flowLocked} checked={!!node.photoRequired}
           onChange={e=>updateNode({photoRequired:e.target.checked})}/> 提交时必须上传现场照片</label>
         <label><input type="checkbox" disabled={flowLocked} checked={!!node.independentReview}
           onChange={e=>updateNode({independentReview:e.target.checked})}/> 审核人须与上一步办理人不同</label>
       </div>}
       <Field label="步骤输出"><input readOnly={flowLocked} value={node.output||''} onChange={e=>updateNode({output:e.target.value})}/></Field>
       {flow.fullSemanticSource?<p>出处见上方完整设计和原报告。</p>:<>
         <details className="flow-proof">
           <summary>步骤依据与原文<small>{shortBasis(node)||'添加依据'}</small></summary>
           <div hidden={!!flow.fullSemanticSource}><Field label="资料依据"><select disabled={flowLocked} value={node.sourceId||''} onChange={e=>updateNode({sourceId:e.target.value})}><option value="">未关联资料</option>{(draft.materials||[]).filter(x=>!x.archived).map(x=><option key={x.id} value={x.id}>{x.name}</option>)}</select></Field><Field label="依据位置或说明"><textarea rows={2} readOnly={flowLocked} value={node.citation||''} onChange={e=>updateNode({citation:e.target.value})} placeholder="例如第3章或具体段落；手工配置也可以说明原因"/></Field>{materialConfirmationIssue(draft,node.sourceId,canonicalMaterials,materialStatusRead)&&<><p role="status">{materialConfirmationIssue(draft,node.sourceId,canonicalMaterials,materialStatusRead)}</p>{onRefreshMaterials&&<Btn ghost disabled={materialStatusRead==="loading"} onClick={onRefreshMaterials}>重新核对资料状态</Btn>}</>}{node.sourceId&&<Btn ghost icon="FileText" onClick={()=>openFile(draft.materials.find(m=>m.id===node.sourceId)||{id:node.sourceId,name:'关联资料'})}>查看原资料</Btn>}<small>修改后，旧依据转入历史。</small></div>{!flow.fullSemanticSource&&basisEvidence(node,'step')}
         </details>
         {materialConfirmationIssue(draft,node.sourceId,canonicalMaterials,materialStatusRead)&&<p role="status" className="flow-warning">步骤资料待核对，请展开步骤依据。</p>}
       </>}
       <details className="setup-routing"><summary>下一步与条件分支</summary><Field label="下一步骤"><select disabled={flowLocked} value={node.nextId||'auto'} onChange={e=>updateNode({nextId:e.target.value})}><option value="auto">按列表顺序进入下一步</option><option value="end">结束流程</option>{flow.steps.filter(s=>s.id!==node.id).map(s=><option key={s.id} value={s.id}>{s.name||'未命名步骤'}</option>)}</select></Field><Field label={flow.fullSemanticSource?'完成后的分支条件（不是开始前提）':'满足什么条件才进入上述步骤（可选）'}><input readOnly={flowLocked} value={node.condition||''} onChange={e=>updateNode({condition:e.target.value})}/></Field>{node.condition&&<Field label="条件不满足时"><select disabled={flowLocked} value={node.elseId||'end'} onChange={e=>updateNode({elseId:e.target.value})}><option value="end">结束流程</option>{flow.steps.filter(s=>s.id!==node.id).map(s=><option key={s.id} value={s.id}>{s.name||'未命名步骤'}</option>)}</select></Field>}</details>
       {runtime&&<details className="flow-tools">
         <summary>{node.agent==='人工确认'?'可用工具':'执行能力'}
           <small>{Object.hasOwn(node,'bindingReview')?'待重新核对':node.agent==='人工确认'?(node.planning_tools?.length?node.planning_tools.length+' 项':'可选'):node.execution?.capability_id?'已配置':'待选择'}</small>
         </summary>
         {runtime&&node.agent==='人工确认'&&<PlanningToolConfig node={node} onChange={planning_tools=>updateNode({planning_tools})} onBindingReviewed={bindingReviewed} onRemoveIncompatibleBinding={removeIncompatibleBinding} Btn={Btn}/>}{runtime&&node.agent!=='人工确认'&&<WorkflowAbilityConfig node={node} flow={flow} onChange={execution=>updateNode({execution})} onBindingReviewed={bindingReviewed} onRemoveIncompatibleBinding={removeIncompatibleBinding} Btn={Btn} Field={Field}/>}
       </details>}
     </div>:<p className="muted">选择或添加一个步骤。</p>}
     {business&&!flow.fullSemanticSource&&<details className="flow-proof" key={business}>
       <summary>业务依据与原文<small>{shortBasis(flow)}</small></summary>
       {basisEvidence(flow,'business')}
     </details>}
   </section>
 </div>
 <div className="composer" hidden={!!flow.fullSemanticSource||!canManage}>
   <div className="row">
     <h2>告诉智能体如何修改</h2>
     <textarea aria-label="业务流程修改要求" rows={1} value={input}
       onChange={e=>{setInput(e.target.value);commit({...live.current,setupNotes:{...live.current.setupNotes,[business]:e.target.value}});}}
       placeholder={runtime?'可修改业务清单、步骤、角色或依据，例如把复核人改为值班主管':'例如：添加步骤：人工核验'}/>
     <Btn icon="Mic" onClick={()=>runtime&&onVoice?onVoice('business_instruction',business):setModal('voice')}>语音输入</Btn>
     <Btn primary disabled={flowLocked||!input.trim()} onClick={askChange}>预览修改</Btn>
     {runtime&&<Btn disabled={flowLocked||!names.length} onClick={()=>onUnderstand?.(SOURCE_REVIEW_INSTRUCTION,'edit','new')}>对照资料复核业务流程</Btn>}
   </div>
 </div>
 {handlingScope?.commitScope===commitScope&&business===handlingScope.business&&<HandlingPreview businessName={business} flow={flow} selectedStepId={node?.id} onClose={()=>setHandlingScope(null)}/>}
 </>}
 {step===0?<>
   {error&&<div className="error" role="alert">{error}<Btn onClick={()=>commit(live.current)}>重试保存</Btn></div>}
   <div className="notice" role="status">{notice||(runtime?'配置自动提交服务器，保存进度见页面顶部。':'填写内容自动保存到当前浏览器，刷新后可以继续。')}</div>
   <footer><div className="row"><Btn onClick={()=>commit(draft)}>保存草稿</Btn></div>
     <Btn primary icon="ArrowRight" onClick={next}>继续核对业务与流程</Btn>
   </footer>
 </>:<>
   {error&&<div className="error" role="alert">{error}{unsubmitted.current.has(commitScope)&&<Btn onClick={()=>commit(live.current)}>重试保存</Btn>}</div>}
   <footer>
     <div className="row">
       <Btn icon="ArrowLeft" onClick={()=>{if(allowQuoteLeave()&&(!canManage||commit(draft)))onGo(step-1);}}>返回领域与资料</Btn>
       {runtime&&business&&<DraftContentReview onIndustry={onIndustry} key={commitScope+':'+business} account={account} business={business} flow={flow} workspace={draft} liveWorkspace={()=>live.current} canonicalMaterials={canonicalMaterials} materialStatusRead={materialStatusRead} canManage={canManage} prepareDraft={prepareReportSource} onAdopt={onContentReviewAdopt} Btn={Btn}/>}
       {business&&!flow.candidateKey&&<span className="flow-confirm-state" role="status">
         {requiresReview?'请先核对流程来源':flowIssues[0]||(reachable.size<flow.steps.length?'有步骤未接入流程，请检查分支':confirmed?'当前流程已确认':'请核对当前流程')}
       </span>}
     </div>
     <div className="row">
       {business&&(!flow.candidateKey||!confirmationBlocked||confirmed)&&<Btn primary={!confirmed} icon="Check" disabled={confirmationBlocked||confirmed}
         onClick={()=>updateFlow({},true)}>确认当前业务流程</Btn>}
       <Btn primary={confirmed||!canManage} icon="ArrowRight" onClick={next}>继续接入资源与能力</Btn>
     </div>
   </footer>
   {runtime&&step===1&&business&&<details className="media-form" onToggle={event=>{if(!event.currentTarget.open&&authoredGuard.current&&!authoredGuard.current()){event.currentTarget.open=true;setError('人工编制原稿或原申请尚待核对，未收起入口。');return;}setAuthoredOpen(event.currentTarget.open);}}><summary>为当前业务配置运行期资料处理</summary><p>选择文档资料处理、已保存图像技术复核、业务建议与补充观测，或先准备资料再分析。保留原人工步骤，明确真实工具与负责人；采用之后仍按原五步生成和启用。</p>{authoredOpen&&<AuthoredWorkflowDesignerV243 key={commitScope+':'+business} businessName={business} account={account} api={authoredWorkflowAPI} configurationSaved={authoredConfigurationSaved&&!busy&&!unsubmitted.current.has(commitScope)&&typedRequestJSON(draft)===typedRequestJSON(workspace)} onAdopted={acceptAuthoredReadback} onRegisterGuard={registerAuthoredGuard} onOpenAutomation={()=>onGo(3)}/>}</details>}
 </>}
 {modal==='businesses'&&<BusinessListDialog key={runtime?account.workspace_id+':'+account.username:'prototype'} runtime={runtime} account={account} surface="business" onSave={onSave} workspace={draft} onCommit={next=>commit(next)} onApplied={rows=>{setBusiness(rows.find(r=>r.original===business)?.name.trim()||rows[0]?.name.trim()||'');setSelected(null);}} Btn={Btn} Field={Field} Dialog={Dialog} onClose={closeModal}/>}
 {modal&&modal!=='businesses'&&<Dialog title={{upload:'上传业务资料',preview:'查看原资料',archive:preview?.archived?'恢复资料':'归档资料',voice:'语音输入',understand:'理解资料与规划流程',removeStep:'移除流程步骤',suggestion:'确认业务流程修改'}[modal]} onClose={closeModal}><div className="modal-body">{error&&<p className="error" role="alert">{error}</p>}{modal==='upload'&&<><p>{runtime?'原件保存到当前平台服务器并核对摘要，不发送云模型。支持PDF、DOCX、TXT、CSV、XLSX等格式，单个文件不超过20MB。':'原件保存在当前浏览器，不上传外部服务。支持PDF、DOCX、TXT、CSV、XLSX等格式，单个文件不超过50MB。'}</p>{files.map((f,i)=><div className="result-row" key={i}><span>{f.name}</span><span className={f.error?'warning-text':''}>{f.state}</span></div>)}{busy&&<p role="status">正在保存原文件；取消只停止剩余文件，已保存资料保留。</p>}<div className="actions"><Btn onClick={closeModal}>{busy?'取消剩余文件':'返回领域与资料'}</Btn>{!busy&&<Btn icon="Plus" onClick={pickFiles}>继续添加文件</Btn>}{!busy&&files.some(f=>f.error)&&<Btn primary onClick={()=>upload(files.filter(f=>f.error))}>重试失败文件</Btn>}</div></>}{modal==='preview'&&<>{preview?.loading?<p>正在读取已保存的原件……</p>:<><h3>{preview?.name}</h3>{preview?.text!==null&&preview?.text!==undefined?<Field label="原文内容"><textarea rows={14} readOnly value={preview.text}/></Field>:<p className="info">{preview?.reason||'请重试读取原文件。'}</p>}{preview?.url&&<>{runtime?<><a className="runtime-download" href={'/api/setup/materials/'+preview.id+'/content'} download={preview.name}>下载原文件</a><small>原件已从服务器读回并核对摘要；解析结果包含原文位置，复杂图片及扫描页需增强解析。</small></>:<><Btn disabled title="当前内置浏览器的原件下载尚未通过验证">下载原文件 · 待接入导出</Btn><small>原件仍保存在当前浏览器。当前可查看文本原文；原件导出以及PDF、DOCX在线预览尚未接入可用服务。</small></>}</>}</>}<div className="actions">{error&&<Btn onClick={()=>openFile(preview)}>重试读取</Btn>}<Btn primary onClick={closeModal}>返回配置</Btn></div></>}{modal==='archive'&&<><p>“{preview?.name}”{preview?.archived?'将恢复到在用资料。':'将移到已归档资料；原文件保留，可随时恢复。引用它的业务流程需要核对后再次确认。'}</p><div className="actions"><Btn onClick={closeModal}>取消</Btn><Btn primary onClick={archiveFile}>确认{preview?.archived?'恢复':'归档'}</Btn></div></>}{modal==='voice'&&<><p className="info">语音转写服务尚未接入。请使用文字输入，已填写内容会保留。</p><div className="actions"><Btn primary onClick={closeModal}>使用文字输入</Btn></div></>}{modal==='understand'&&<><p className="info">自动理解与流程规划服务尚未接入。业务说明和已保存资料会保留，当前可以先手工核对业务与流程。</p><p>你可以根据原文手工编辑业务与流程，资料依据会随步骤保存。</p><div className="actions"><Btn onClick={closeModal}>返回领域与资料</Btn><Btn primary onClick={()=>{closeModal();next();}}>手工配置业务与流程</Btn></div></>}{modal==='removeStep'&&<><p>移除“{node?.name||'当前步骤'}”。指向它的跳转会恢复为顺序执行或结束流程，当前业务需要重新确认。</p><div className="actions"><Btn onClick={closeModal}>取消</Btn><Btn primary onClick={()=>{const backup={...draft.flowRecovery,[business]:flow};if(commit({...saveFlow(draft,business,removeStep(flow,node.id)),flowRecovery:backup},'步骤已移除；可恢复移除前的流程。')){setSelected(null);closeModal();}}}>确认移除步骤</Btn></div></>}{modal==='suggestion'&&<><blockquote>{proposal?.label}</blockquote><p>仅修改配置草稿，流程修改后需要重新确认；不会触发真实任务。</p><div className="actions"><Btn onClick={closeModal}>取消</Btn><Btn primary onClick={()=>{if(commit(proposal.apply())){setInput('');closeModal();}}}>确认应用</Btn></div></>}</div></Dialog>}
 </main>;
}
