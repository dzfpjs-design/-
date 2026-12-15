import test from 'node:test';
import assert from 'node:assert/strict';
import {initialWorkspace} from '../src/catalog.js';
import {emptyFlow,saveFlow,flowFor,scenarioSections,flowConfirmed,removeStep,reorderStep,appendFlowStep,setupSuggestion,setMaterialArchived} from '../src/setup-schema.js';
import {changeBusinesses} from '../src/business-schema.js';
import {gatewaySuggestion,resourceSuggestion} from '../src/config-suggestions.js';
import {WORKSPACE_KEY,loadWorkspace,persistWorkspace,restoreWorkspace} from '../src/workspace-store.js';
import {reviewConfiguration} from '../src/review-schema.js';
const flow=()=>({...emptyFlow(),trigger:'人工发起',output:'核对记录',steps:[{id:'a',name:'核验',agent:'人工确认',role:'负责人',output:'结论',sourceId:'file',citation:'第1段',nextId:'end'}]});
const fixture=()=>({...initialWorkspace(),businesses:['核对'],instanceProfile:{name:'核对配置',domain:'通用'},materials:[{id:'file',name:'资料.txt',hash:'x'}]});
test('流程确认随目的、资料、领域修改失效，并保留证据',()=>{let w=saveFlow(fixture(),'核对',flow(),true,'now');assert.ok(flowConfirmed(w,flowFor(w,'核对')));assert.equal(flowFor(w,'核对').steps[0].citation,'第1段');assert.equal(flowConfirmed({...w,instanceProfile:{...w.instanceProfile,domain:'变化'}},flowFor(w,'核对')),false);assert.equal(flowConfirmed({...w,materials:[{...w.materials[0],archived:true}]},flowFor(w,'核对')),false);w=saveFlow(w,'核对',{...flowFor(w,'核对'),steps:[{...flowFor(w,'核对').steps[0],purpose:'新目的'}]});assert.equal(flowConfirmed(w,flowFor(w,'核对')),false);});
test('缺项禁止确认、分支删除修复、重排保留步骤身份',()=>{assert.throws(()=>saveFlow(fixture(),'核对',emptyFlow(),true),/至少一个/);const f={steps:[{id:'a',nextId:'b',elseId:'b'},{id:'b',nextId:'end'}]};assert.equal(removeStep(f,'b').steps[0].nextId,'auto');assert.equal(removeStep(f,'b').steps[0].elseId,'end');assert.equal(reorderStep(f,'b',-1).steps[0].id,'b');});
test('业务改名同步流程，未知自然语言不套用预设内容',()=>{const w=saveFlow(fixture(),'核对',flow(),true);const renamed=changeBusinesses(w,[{original:'核对',name:'自定义核对'}]);assert.equal(flowFor(renamed,'自定义核对').steps[0].name,'核验');assert.ok(setupSuggestion('今天的天气如何',w,'核对').error);const changed=setupSuggestion('把核验的负责人改为值班主管',w,'核对').apply();assert.equal(changed.flows['核对'].steps[0].role,'值班主管');assert.equal(setupSuggestion('把核验的依据说明改为第二章',w,'核对').apply().flows['核对'].steps[0].citation,'第二章');});
test('网关建议取实际值、多选独立、非法重试与凭证拒绝',()=>{const p=gatewaySuggestion('连接超时改为75秒，最多重试4次',{timeout:30,retries:2});assert.deepEqual(p.rows.map(x=>[x[0],x[3]]),[['timeout',75],['retries',4]]);assert.ok(gatewaySuggestion('重试8次',{}).error);assert.ok(gatewaySuggestion('接入传感器',{}).error);assert.ok(resourceSuggestion('接入摄像头').error);assert.equal(resourceSuggestion('记录需求：水位识别模型').name,'水位识别模型');assert.ok(resourceSuggestion('记录需求：password=abcdefghijk').error);});
function storage(){const map=new Map();return {map,getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v)};}
test('本地保存失败不覆盖已存记录，备份恢复保留工作',()=>{const s=storage(),w=fixture();persistWorkspace(s,w);const original=s.getItem(WORKSPACE_KEY);const fail={...s,setItem(){throw Error('quota');}};assert.throws(()=>persistWorkspace(fail,{...w,notes:'changed'}),/quota/);assert.equal(s.getItem(WORKSPACE_KEY),original);persistWorkspace(s,{...w,notes:'changed'});s.map.set(WORKSPACE_KEY,'{corrupt');assert.throws(()=>loadWorkspace(s),/不会覆盖/);assert.equal(s.getItem(WORKSPACE_KEY),'{corrupt');assert.equal(restoreWorkspace(s).instanceProfile.name,'核对配置');});
test('交互预览不能消除真实模型与设备接入缺口',()=>{const w=fixture();const r=w.resources.find(r=>r.category==='models');Object.assign(r,{status:'added',caps:['文本推理'],checks:{'文本推理':'passed'},verificationOrigin:'interaction-preview'});w.connections.find(c=>c.id===r.connection).status='verified';assert.ok(reviewConfiguration(w,null).required.some(i=>i.id==='models'));assert.ok(reviewConfiguration(w,null).dataPlan.some(i=>i.name==='文档及提取的信息'));});

test('归档与恢复资料都撤销关联流程确认，原件引用保留',()=>{let w=saveFlow(fixture(),'核对',flow(),true);w=setMaterialArchived(w,'file',true);w=setMaterialArchived(w,'file',false);assert.equal(flowConfirmed(w,flowFor(w,'核对')),false);assert.equal(flowFor(w,'核对').steps[0].sourceId,'file');assert.equal(w.materials[0].hash,'x');});

test('显式串行后继在移动、追加后与图一致，条件分支不被串行覆盖',()=>{
 const linear={steps:[{id:'a',nextId:'b'},{id:'b',nextId:'c'},{id:'c',nextId:'end'}]};
 const moved=reorderStep(linear,'b',1);
 assert.deepEqual(moved.steps.map(s=>[s.id,s.nextId]),[['a','c'],['c','b'],['b','end']]);
 assert.equal(appendFlowStep(moved,{id:'d'}).steps[2].nextId,'d');
 assert.deepEqual(linear.steps.map(s=>s.nextId),['b','c','end']);
 const branched={steps:[{id:'a',condition:'需要复核',nextId:'b',elseId:'c'},...linear.steps.slice(1)]};
 const changes=reorderStep(branched,'c',-1);
 assert.deepEqual(changes.steps[0],branched.steps[0]);
 assert.equal(appendFlowStep(branched,{id:'d'}).steps[2].nextId,'end');
 const draft=saveFlow(fixture(),'核对',flow(),true,'now');
 const result=setupSuggestion('添加步骤：复核',draft,'核对').apply();
 const after=flowFor(result,'核对');
 assert.equal(after.steps[0].nextId,after.steps[1].id);
 assert.equal(after.confirmedSignature,null);
});

test('场景分组跟随确认、改名和持久化，未匹配或重复归属的业务仍可见',()=>{
 const groups=[{name:'现场巡查',keys:['visit','unmatched','conflict']},{name:'独立业务',keys:['conflict']}];
 const original={...fixture(),scenarioGroups:groups,businesses:['核对','临时任务','待核归属'],
  flows:{待核归属:{...flow(),candidateKey:'conflict'}}};
 const initial=saveFlow(original,'核对',{...flow(),candidateKey:'visit'},true,'now');
 const ws=changeBusinesses(initial,[{original:'核对',name:'现场复核'},{original:'临时任务',name:'临时任务'},{original:'待核归属',name:'待核归属'}]);
 const store=storage();persistWorkspace(store,ws);
 const restored=loadWorkspace(store),current=flowFor(restored,'现场复核');
 const edited=saveFlow(restored,'现场复核',{...current,output:'复核结果'},false);
 const confirmed=saveFlow(edited,'现场复核',flowFor(edited,'现场复核'),true,'later');
 assert.deepEqual(confirmed.scenarioGroups,groups);
 assert.deepEqual(scenarioSections(confirmed),[
  {name:'现场巡查',businesses:['现场复核']},{name:'',businesses:['临时任务','待核归属']}]);
 assert.deepEqual(scenarioSections({...confirmed,scenarioGroups:null}),[{name:'',businesses:confirmed.businesses}]);
});
