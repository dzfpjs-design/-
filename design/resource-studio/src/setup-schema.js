import {withoutSecrets} from './catalog.js';
import {stableStringify,sameSignature} from './content-signature.js';
import {businessNames,changeBusinesses} from './business-schema.js';
import {flowSourceIds} from './flow-sources.mjs';
import {synchronizeFlowBasis} from './flow-basis-integrity.mjs';
export const configurationSteps=[{view:'domain',label:'领域与资料'},{view:'flows',label:'业务与流程'},{view:'resources',label:'资源与能力'},{view:'automation',label:'自动化范围'},{view:'review',label:'检查与生成'}];
export const setupViews=['domain','flows'];
export function canonicalConfigurationView(view){if(view==='materials')return 'domain';return [...configurationSteps.map(s=>s.view),'gateways'].includes(view)?view:'resources';}

export function emptyFlow(){return {trigger:'',output:'',steps:[],confirmedAt:null,confirmedSignature:null};}
export function flowFor(w,name){const seen=new Set();while(name&&!seen.has(name)){seen.add(name);if(w.flows?.[name])return w.flows[name];name=w.businessAliases?.[name];}return emptyFlow();}
// Group only adopted candidates with an unambiguous link. Renaming a business
// keeps that link; manual entries and previous workspaces remain reachable.
export function scenarioSections(workspace){
  const sections=[],byKey=new Map(),unassigned=[];
  for(const item of Array.isArray(workspace.scenarioGroups)?workspace.scenarioGroups:[]){
    if(typeof item?.name!=='string'||!item.name.trim()||!Array.isArray(item.keys))continue;
    const section={name:item.name.trim(),businesses:[]};
    for(const key of new Set(item.keys)){
      if(typeof key==='string'&&key)byKey.set(key,byKey.has(key)?null:section);
    }
    sections.push(section);
  }
  for(const name of businessNames(workspace)){
    const section=byKey.get(flowFor(workspace,name).candidateKey);
    (section?.businesses||unassigned).push(name);
  }
  if(unassigned.length)sections.push({name:'',businesses:unassigned});
  return sections.filter(section=>section.businesses.length);
}

export function fullSemanticSignatureContext(w,flow){
 const invalid=()=>{throw Error('完整设计与当前业务的对应关系无法核对，原配置保留，不能确认或执行。');};
 if(!Object.hasOwn(w,'fullSemanticDesigns')){if(Object.hasOwn(flow,'fullSemanticSource'))invalid();return null;}
 if(!Array.isArray(w.fullSemanticDesigns))invalid();const names=new Set(),handoffs=new Set();
 const family=schema=>schema==='report-full-semantic-design-v1'?{flow:'report-full-semantic-flow-ref-v1',signature:'report-full-semantic-signature-context-v1'}:schema==='report-object-semantic-design-v169'?{flow:'report-object-semantic-flow-ref-v169',signature:'report-object-semantic-signature-v169'}:null;
 for(const d of w.fullSemanticDesigns){const known=family(d?.schema);if(!known||!Array.isArray(d.business_bindings)||!Array.isArray(d.result?.businesses)||d.business_bindings.length!==d.result.businesses.length||handoffs.has(d.handoff_id))invalid();handoffs.add(d.handoff_id);for(const [i,b] of d.business_bindings.entries()){const named=w.flows?.[b.name],m=named?.fullSemanticSource;if(b.candidate_index!==i||b.name!==d.result.businesses[i].name||names.has(b.name)||m?.schema!==known.flow||m.handoff_id!==d.handoff_id||m.design_hash!==d.design_hash||m.candidate_index!==i)invalid();names.add(b.name);}}
 if(!Object.hasOwn(flow,'fullSemanticSource'))return null;
 const m=flow.fullSemanticSource,d=w.fullSemanticDesigns.find(d=>d.handoff_id===m?.handoff_id),i=m?.candidate_index,b=d?.result.businesses[i],binding=d?.business_bindings[i];if(!m||Object.keys(m).sort().join(',')!=='business_hash,candidate_index,design_hash,handoff_id,schema'||!d||!b||!binding||!Number.isInteger(i)||m.design_hash!==d.design_hash||m.schema!==family(d.schema)?.flow||typeof m.business_hash!=='string'||!/^[a-f0-9]{64}$/.test(m.business_hash)||flow.trigger!==b.trigger||flow.output!==b.output||!Array.isArray(flow.steps)||flow.steps.length!==b.steps.length)invalid();
 for(const [j,s] of b.steps.entries()){const expected={id:binding.step_ids[j],name:s.name,purpose:s.purpose,agent:s.agent,role:s.role,output:s.output,condition:s.branch_condition,nextId:s.next_index===null?'end':binding.step_ids[s.next_index],elseId:s.else_index===null?'end':binding.step_ids[s.else_index]};if(Object.entries(expected).some(([k,v])=>flow.steps[j][k]!==v))invalid();}
 return {schema:family(d.schema).signature,handoff_id:d.handoff_id,design_hash:d.design_hash,candidate_index:i,business_hash:m.business_hash};
}
export function flowSignature(w,flow){const report=flow.reportSource?{reportSource:flow.reportSource}:{},context=fullSemanticSignatureContext(w,flow),semantic=context?{fullSemanticSource:flow.fullSemanticSource,fullSemanticContext:context}:{};const basis=flow.citations?.length||flow.inferenceReason?{citations:flow.citations||[],inferenceReason:flow.inferenceReason||''}:{};const pending=Array.isArray(flow.candidateUnresolvedSources)&&flow.candidateUnresolvedSources.length?{candidateUnresolvedSources:flow.candidateUnresolvedSources}:{};return stableStringify(withoutSecrets({domain:w.instanceProfile?.domain||'',goal:w.instanceProfile?.goal||'',trigger:flow.trigger,output:flow.output,steps:flow.steps,...report,...semantic,sources:flowSourceIds(flow).map(id=>{const m=w.materials?.find(x=>x.id===id);return {id,name:m?.name,hash:m?.hash,archived:!!m?.archived,missing:!m};}),...basis,...pending}));}
export function materialConfirmationIssue(w,id,canonicalMaterials,readStatus){
 if(!id)return '';
 const material=w.materials?.find(item=>item.id===id);
 if(!material||material.archived)return '资料依据已归档或不存在';
 if(canonicalMaterials!==undefined){
  if(readStatus==='loading')return '正在核对关联资料，暂不能确认';
  if(readStatus==='failed')return '服务器资料状态读取失败，请刷新后再确认';
  const current=canonicalMaterials.find(item=>item.id===id);
  if(!current)return '服务器清单暂未找到关联资料，请核对原件后再确认';
  if(current.archived)return '服务器已归档关联资料，暂不能确认';
  if(material.hash&&current.hash!==material.hash)return '关联资料的原件摘要不一致，请核对后再确认';
  if(current.status!=='parsed')return '关联资料解析尚未完成或待核对，暂不能确认';
 }else if(material.status&&material.status!=='parsed')return '关联资料解析尚未完成或待核对，暂不能确认';
 return '';
}
export function flowProblems(w,flow,canonicalMaterials,readStatus){const out=[];if(Object.hasOwn(flow,'candidateUnresolvedSources')&&(!Array.isArray(flow.candidateUnresolvedSources)||flow.candidateUnresolvedSources.length))out.push('业务依据待核，请重新核对');if(flow.fullSemanticSource)out.push('完整设计仍待来源与执行条件核对，当前不能确认或启用业务');if(flow.reportSource&&!flow.reportSource.source_review_id)out.push('报告候选来源尚未完成服务器复核，不能确认流程');if(!flow.trigger?.trim())out.push('请填写业务何时启动');if(!flow.output?.trim())out.push('请填写业务最终产出');if(!flow.steps?.length)out.push('请添加至少一个流程步骤');const ids=new Set((flow.steps||[]).map(s=>s.id));for(const [i,s] of (flow.steps||[]).entries()){const prefix='步骤 '+(i+1)+'：';if(Object.hasOwn(s,'candidateUnresolvedSources')&&(!Array.isArray(s.candidateUnresolvedSources)||s.candidateUnresolvedSources.length))out.push(prefix+'依据待核，请重新核对');if(!s.name?.trim())out.push(prefix+'请填写名称');if(!s.agent)out.push(prefix+'请选择负责角色');if(s.agent==='人工确认'&&!s.role?.trim())out.push(prefix+'请指定人工确认角色');if(!s.output?.trim())out.push(prefix+'请填写输出');if(s.sourceId&&!w.materials?.some(m=>m.id===s.sourceId&&!m.archived)||flowSourceIds({steps:[s]}).some(id=>!w.materials?.some(m=>m.id===id&&!m.archived)))out.push(prefix+'资料依据已归档或不存在');const materialIssue=materialConfirmationIssue(w,s.sourceId,canonicalMaterials,readStatus);if(materialIssue&&!out.includes(prefix+materialIssue))out.push(prefix+materialIssue);if(s.nextId&&s.nextId!=='auto'&&s.nextId!=='end'&&!ids.has(s.nextId))out.push(prefix+'下一步骤已移除');if(s.nextId===s.id)out.push(prefix+'不能直接跳回自身');if(s.condition?.trim()&&(!s.elseId||s.elseId!=='end'&&!ids.has(s.elseId)))out.push(prefix+'请指定条件不满足时的去向');}if(flowSourceIds({steps:[],citations:flow.citations}).some(id=>!w.materials?.some(m=>m.id===id&&!m.archived)))out.push('业务流程：资料依据已归档或不存在');for(const id of flowSourceIds({steps:[],citations:flow.citations})){const issue=materialConfirmationIssue(w,id,canonicalMaterials,readStatus);if(issue)out.push('业务依据：'+issue);}return out;}
export function flowConfirmed(w,flow,canonicalMaterials,readStatus){return !flow.fullSemanticSource&&!!flow.confirmedSignature&&sameSignature(flow.confirmedSignature,flowSignature(w,flow))&&!flowProblems(w,flow,canonicalMaterials,readStatus).length;}
export function saveFlow(w,name,flow,confirm=false,now=new Date().toISOString(),sourceReview,canonicalMaterials,readStatus){const filtered=withoutSecrets(flow);if(JSON.stringify(filtered)!==JSON.stringify(flow))throw Error('流程中不能包含密钥或密码。');const clean=synchronizeFlowBasis(flowFor(w,name),filtered);if(confirm){if(clean.reportSource&&(!sourceReview?.valid||sourceReview.signature!==flowSignature(w,clean)))throw Error('请先完成当前流程的服务器来源复核；原草稿保留。');const issues=flowProblems(w,clean,canonicalMaterials,readStatus);if(issues.length)throw Error(issues.join('；'));clean.confirmedSignature=flowSignature(w,clean);clean.confirmedAt=now;}else{clean.confirmedSignature=null;clean.confirmedAt=null;}return {...w,flows:{...w.flows,[name]:clean}};}
// Imported linear flows may pin each successor explicitly. Keep the displayed
// order and the execution order together, without rewriting a conditional edge.
function followsList(steps){
  return steps.every((step,i)=>!step.condition?.trim()&&
    (!step.nextId||step.nextId==='auto'||step.nextId===(steps[i+1]?.id||'end')));
}
export function reorderStep(flow,id,move){
  const i=flow.steps.findIndex(s=>s.id===id),j=i+move;
  if(i<0||j<0||j>=flow.steps.length)return flow;
  const steps=[...flow.steps];
  [steps[i],steps[j]]=[steps[j],steps[i]];
  if(followsList(flow.steps)){
    for(const [index,step] of steps.entries()){
      if(step.nextId&&step.nextId!=='auto')steps[index]={...step,nextId:steps[index+1]?.id||'end'};
    }
  }
  return {...flow,steps};
}
export function appendFlowStep(flow,step){
  const steps=[...flow.steps],last=steps.at(-1);
  if(last?.nextId==='end'&&followsList(steps))steps[steps.length-1]={...last,nextId:step.id};
  return {...flow,steps:[...steps,step]};
}
export function removeStep(flow,id){return {...flow,steps:flow.steps.filter(s=>s.id!==id).map(s=>({...s,nextId:s.nextId===id?'auto':s.nextId,elseId:s.elseId===id?'end':s.elseId}))};}
export function setupSuggestion(text,w,name){if(withoutSecrets({text}).text!==text)return {error:'说明中可能含凭证，请删除后再提交。'};const add=/^(?:新增|添加)业务[：:\s]+(.+)$/.exec(text.trim());if(add){const names=businessNames(w);if(names.includes(add[1].trim()))return {error:'该业务已存在。'};return {label:'新增业务：'+add[1].trim(),apply:()=>changeBusinesses(w,[...names.map(n=>({original:n,name:n})),{name:add[1].trim()}])};}const step=/^(?:新增|添加)步骤[：:\s]+(.+)$/.exec(text.trim());if(step&&name)return {label:'为“'+name+'”添加步骤：'+step[1].trim(),apply:()=>saveFlow(w,name,appendFlowStep(flowFor(w,name),{id:crypto.randomUUID(),name:step[1].trim(),purpose:'',agent:'业务智能体',role:'',output:'',sourceId:'',citation:'',nextId:'auto',condition:'',elseId:'end'}))};const role=/^(?:将|把)?(.+?)(?:的负责人|的负责角色|负责人|负责角色)(?:改为|设为)[：:\s]*(.+)$/.exec(text.trim());if(role&&name){const f=flowFor(w,name),s=f.steps.find(s=>s.name===role[1].trim());if(s)return {label:s.name+'：人工确认角色 → '+role[2].trim(),apply:()=>saveFlow(w,name,{...f,steps:f.steps.map(x=>x.id===s.id?{...x,agent:'人工确认',role:role[2].trim()}:x)})};}const field=/^(?:将|把)?(.+?)的(目的|输出|依据说明)(?:改为|设为)[：:\s]*(.+)$/.exec(text.trim());if(field&&name){const f=flowFor(w,name),s=f.steps.find(s=>s.name===field[1].trim()),key={目的:'purpose',输出:'output',依据说明:'citation'}[field[2]];if(s)return {label:s.name+'：'+field[2]+' → '+field[3].trim(),apply:()=>saveFlow(w,name,{...f,steps:f.steps.map(x=>x.id===s.id?{...x,[key]:field[3].trim()}:x)})};}return {error:'目前支持“新增业务：名称”“添加步骤：名称”、“把步骤名称的负责人改为角色”或调整步骤的目的、输出、依据说明。通用模型理解尚未接入。其他修改可直接在表单中完成。'};}

export function setMaterialArchived(w,id,archived){return {...w,materials:(w.materials||[]).map(m=>m.id===id?{...m,archived}:m),flows:Object.fromEntries(Object.entries(w.flows||{}).map(([name,f])=>[name,flowSourceIds(f).includes(id)?{...f,confirmedSignature:null,confirmedAt:null}:f]))};}
