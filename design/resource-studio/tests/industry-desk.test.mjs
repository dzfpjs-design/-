// Real desk and browser events, scripted transport. Server authorization, storage
// and idempotency have separate integration coverage in test_industry_tasks.py.
import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {join} from 'node:path';
import React,{act} from 'react';
import {JSDOM} from 'jsdom';
import {build} from 'vite';

const project=fileURLToPath(new URL('..',import.meta.url));
let dir,Desk,dom,createRoot;
before(async()=>{
  dir=await mkdtemp(join(project,'.test-desk-'));
  dom=new JSDOM('<main></main>',{url:'https://desk.invalid/setup/'});
  const {window}=dom;
  Object.assign(globalThis,{window,document:window.document,location:window.location,history:window.history,
    sessionStorage:window.sessionStorage,FormData:window.FormData,IS_REACT_ACT_ENVIRONMENT:true});
  ({createRoot}=await import('react-dom/client'));
  const built=await build({root:project,configFile:false,logLevel:'error',build:{
    ssr:join(project,'src/IndustryDesk.jsx'),write:false,minify:false,rollupOptions:{output:{inlineDynamicImports:true}}
  }});
  const entry=join(dir,'desk.mjs');
  await writeFile(entry,built.output.find(part=>part.isEntry).code);
  Desk=(await import(pathToFileURL(entry))).default;
});
after(async()=>{dom?.window.close();if(dir)await rm(dir,{recursive:true,force:true});});

const id=crypto.randomUUID(), photo=crypto.randomUUID(), base='/industry-apps/a', path=base+'/tasks/'+id;
const app={id:'a',name:'巡查',domain:'河道',roles:{
  受理岗:{user_id:'first',username:'甲'},现场岗:{user_id:'second',username:'乙'}
},businesses:[{key:'survey',name:'水位复核',steps:[
  {id:'start',name:'核对来源',role:'受理岗',agent:'人工确认',output:'初核结果',condition:'需要复查',nextId:'visit',elseId:'end'},
  {id:'visit',name:'补充现场观测',role:'现场岗',agent:'多模感知智能体',output:'现场结论',nextId:'end'}
]}]};
const at='2026-01-01T00:00:00Z';
const task={id,version:1,title:'核对变动',subject:'一号站点',business_key:'survey',urgent:true,created_at:at,
  status:'pending',can_handle:true,current_step_id:'start',accepted_at:null,history:[],note:'',condition_met:null,attachment_ids:[]};
const accepted={...task,status:'in_progress',version:2,accepted_at:at};
const receipt={step_id:'start',role:'受理岗',username:'甲',accepted_at:at,completed_at:at,note:'需实地复查',
  condition_met:true,attachment_ids:[photo]};

async function mount(t,request,{actor='first',direct=true,file,application=app,role='operator'}={}){
  history.replaceState(null,'',direct?'?task='+id:'?view=industry');
  const container=document.createElement('div');document.body.append(container);
  const root=createRoot(container),calls=[],photos=[],unexpected=[],back=[];
  let guard;
  const props={appId:app.id,account:{user_id:actor,workspace_id:'scope',role},
    onRegisterGuard:fn=>{guard=fn;},onApps(){},async onBack(){back.push(await guard());},
    async requestJSON(url,init={}){
      const method=init.method||'GET';
      calls.push({url,method,body:init.body});
      if(url===base&&method==='GET')return application;
      const reply=await request(url,method,init.body,init.signal);
      if(reply===undefined){unexpected.push([method,url]);throw Error('未预期的请求');}
      return structuredClone(reply);
    },
    async requestFile(url){
      photos.push(url);
      if(file){const response=await file(url);if(response)return response;}
      return {blob:async()=>new Blob(['fixture'],{type:'image/png'})};
    }
  };
  t.after(async()=>{await act(async()=>root.unmount());container.remove();sessionStorage.clear();assert.deepEqual(unexpected,[]);});
  const render=()=>act(async()=>root.render(React.createElement(Desk,props)));
  await render();
  const find=selector=>container.querySelector(selector);
  const button=text=>[...container.querySelectorAll('button')].find(el=>el.textContent.trim()===text);
  async function click(target){
    const el=typeof target==='string'?button(target):target;
    assert.ok(el&&!el.matches(':disabled'),String(target));
    await act(async()=>el.click());
  }
  async function change(selector,value){
    const input=typeof selector==='string'?find(selector):selector;
    assert.ok(input&&!input.matches(':disabled'),String(selector));
    await act(async()=>{
      if(input.type==='file')Object.defineProperty(input,'files',{configurable:true,value:[value]});
      else Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input),'value').set.call(input,value);
      input.dispatchEvent(new window.Event(input.type==='file'||input.tagName==='SELECT'?'change':'input',{bubbles:true}));
    });
  }
  return {find,button,click,change,calls,photos,container,back,async canLeave(){
    let allowed;await act(async()=>{allowed=await guard();});return allowed;
  },async remount(){
    await act(async()=>root.render(null));await render();
  }};
}

test('sign, save, choose a branch and hand off the task with its photo',async t=>{
  const handed={...task,version:5,current_step_id:'visit',can_handle:false,history:[receipt]};
  const sequence=[accepted,{...accepted,version:3,note:receipt.note},
    {...accepted,version:4,note:receipt.note,condition_met:true,attachment_ids:[photo]},handed];
  let current=task,upload;
  const h=await mount(t,(url,method,body)=>{
    if(url===base+'/tasks?bucket=all&offset=0&limit=20'&&method==='GET')return {items:[task],has_more:false};
    if(url===path)return method==='GET'?current:(current=sequence.shift());
    if(url===path+'/photos?step_id=start&version=3'&&method==='POST'){upload=body.get('file');return {id:photo};}
  },{direct:false});
  assert.match(h.find('.ia-row').textContent,/紧急.*待我签收/);
  await h.click(h.find('.ia-row'));
  assert.equal(h.find('textarea'),null);
  await h.click('签收任务');
  await h.change('textarea',receipt.note);
  assert.equal(await h.canLeave(),false);
  assert.ok(h.button('提交并交接').disabled);
  await h.click('保存草稿');
  assert.equal(await h.canLeave(),true);
  await h.remount();
  assert.equal(h.find('textarea').value,receipt.note);
  await h.change('select','true');
  assert.match(h.find('.ia-work').textContent,/下一步.*补充现场观测.*现场岗.*乙/);
  await h.change('[type=file]',new window.File(['abc'],'river.png',{type:'image/png'}));
  assert.equal(upload.name,'river.png');
  assert.ok(h.find('.ia-work .ia-thumb'));
  assert.ok(h.button('保存草稿').disabled);
  await h.click('提交并交接');
  assert.equal(h.find('textarea,[type=file]'),null);
  assert.match(h.find('.ia-work').textContent,/等待签收.*乙/);
  assert.match(h.find('.ia-history').textContent,/甲.*签收.*需实地复查/);
  assert.ok(h.find('.ia-history .ia-thumb'));
  assert.ok(h.photos.length>=2&&h.photos.every(url=>url===path+'/photos/'+photo));
  const writes=h.calls.filter(c=>c.method==='POST'&&c.url===path).map(c=>JSON.parse(c.body));
  assert.deepEqual(writes.map(b=>[b.action,b.version]),[['accept',1],['save',2],['save',3],['advance',4]]);
  assert.deepEqual(writes.at(-1).attachment_ids,[photo]);
  assert.equal(writes.at(-1).condition_met,true);
  assert.equal(writes.at(-1).note,receipt.note);
  assert.equal(new Set(writes.map(b=>b.request_id)).size,4);
});

test('lost response and failed readback retain one exact submission across reload until verified',async t=>{
  const final={...task,version:3,status:'completed',can_handle:false,current_step_id:null,
    history:[{...receipt,note:'无异常',condition_met:false,attachment_ids:[]}]};
  let attempts=0,failRead=false;
  const h=await mount(t,(url,method)=>{
    if(url!==path)return;
    if(method==='GET'){
      if(failRead){failRead=false;throw Error('暂时无法读回');}
      return attempts?final:accepted;
    }
    if(++attempts===1)throw Error('回执丢失');
    failRead=attempts===2;
    return final;
  });
  await h.change('textarea','无异常');await h.change('select','false');
  await h.click('提交并归档');
  assert.match(h.find('[role=alert]').textContent,/回执丢失/);
  assert.equal(await h.canLeave(),false);
  assert.ok(h.button('提交并归档').disabled);
  await h.remount();
  assert.equal(attempts,1);
  await h.click('核对并重试原请求');
  assert.match(h.find('[role=alert]').textContent,/已收到提交回执，暂时无法核对最新记录/);
  await h.click('核对并重试原请求');
  const bodies=h.calls.filter(c=>c.method==='POST').map(c=>c.body);
  assert.equal(bodies.length,3);
  assert.ok(JSON.parse(bodies[0]).request_id);
  assert.equal(new Set(bodies).size,1);
  assert.equal(h.button('核对并重试原请求'),undefined);
  assert.equal(await h.canLeave(),true);
  assert.match(h.find('.ia-work').textContent,/已归档.*无异常/);
  assert.equal(h.find('textarea,select,[type=file]'),null);
  assert.equal(h.find('.ia-history').querySelectorAll('article').length,2);
  assert.equal(sessionStorage.length,0);
});

test('other users see only submitted photos, with recovery on a failed photo read',async t=>{
  let attempts=0;
  const row={...accepted,current_step_id:'visit',can_handle:false,history:[receipt]};
  const h=await mount(t,(url,method)=>url===path&&method==='GET'?row:undefined,
    {actor:'observer',file(){if(++attempts===1)throw Error('暂时无法查看');}});
  assert.match(h.find('.ia-work').textContent,/正在办理.*乙/);
  assert.equal(h.find('textarea,select,[type=file],.ia-work button'),null);
  assert.equal(h.find('.ia-history .ia-thumb'),null);
  await h.click('重试查看');
  assert.ok(h.find('.ia-history .ia-thumb'));
  assert.equal(h.button('移除'),undefined);
  assert.deepEqual(h.photos,[path+'/photos/'+photo,path+'/photos/'+photo]);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

for(const status of [404,409])test('successful creation followed by a '+status+' read retains the same creation request',async t=>{
  let reads=0;
  const h=await mount(t,(url,method)=>{
    if(url===base+'/tasks?bucket=all&offset=0&limit=20'&&method==='GET')return {items:[],has_more:false};
    if(url===base+'/tasks'&&method==='POST')return task;
    if(url===path&&method==='GET'){
      if(++reads===1)throw Object.assign(Error('暂未读到新任务'),{status});
      return task;
    }
  },{direct:false});
  await h.click('发起任务');
  const field=name=>[...h.container.querySelectorAll('.ia-new label')].find(label=>label.textContent===name)?.control;
  await h.change(field('任务名称'),task.title);
  await h.change(field('涉及对象或地点'),task.subject);
  await h.click('发起并查看');
  assert.match(h.find('[role=alert]').textContent,/已收到提交回执，暂时无法核对最新记录/);
  assert.equal(await h.canLeave(),false);
  assert.ok(h.button('发起并查看').matches(':disabled'));
  await h.click('核对并重试原请求');
  const sends=h.calls.filter(c=>c.method==='POST');
  assert.equal(sends.length,2);
  assert.ok(sends.every(c=>c.url===base+'/tasks'&&c.body===sends[0].body));
  assert.ok(JSON.parse(sends[0].body).request_id);
  assert.equal(reads,2);
  assert.equal(await h.canLeave(),true);
  assert.equal(h.button('核对并重试原请求'),undefined);
  assert.equal(new URLSearchParams(location.search).get('task'),id);
  assert.ok(h.button('签收任务'));
});

test('explicit temporary leave passes the parent guard and restores the same unsaved draft',async t=>{
  const h=await mount(t,(url,method)=>url===path&&method==='GET'?accepted:undefined);
  await h.change('textarea','待核查草稿');
  await h.click('返回配置');
  assert.deepEqual(h.back,[]);
  await h.click('继续填写');
  assert.equal(h.find('textarea').value,'待核查草稿');
  await h.click('返回配置');
  await h.click('暂存在本页并离开');
  assert.deepEqual(h.back,[true]);
  await h.remount();
  assert.equal(h.find('textarea').value,'待核查草稿');
  assert.equal(await h.canLeave(),false);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('observation findings stay in the saved draft and are distinct from public reference frames',async t=>{
  let row={...accepted,current_step_id:'visit',coordination:{stage:'observe',inventory:'演练'},findings:{}};
  const h=await mount(t,(url,method,data)=>{
    if(url!==path)return;
    if(method==='POST'){
      const body=JSON.parse(data);
      assert.equal(body.action,'save');
      row={...row,note:body.note,findings:body.findings,version:row.version+1};
    }
    return row;
  });
  await h.change('textarea','记录观测时间和位置');
  assert.ok(h.button('提交并归档').disabled);
  await h.change('[aria-label="摄像头结果"]','alarm');
  await h.change('[aria-label="环境传感器结果"]','clear');
  await h.click('保存草稿');
  await h.remount();
  assert.deepEqual(row.findings,{camera:'alarm',sensor:'clear'});
  assert.equal(h.find('[aria-label="环境传感器结果"]').value,'clear');
  assert.equal(h.find('[aria-label="遥感影像结果"]').value,'');
  assert.ok(!h.button('提交并归档').disabled);
  assert.equal(h.photos.length,0);
  assert.ok(h.button('公开画面'));
});

test('uncertain flight receipt checks original request without resending after reload',async t=>{
  let row={...accepted,current_step_id:'visit',coordination:{stage:'dispatch',flight:null}};
  const messages=[];
  const h=await mount(t,(url,method,data)=>{
    if(url===path&&method==='GET')return row;
    if(url===path+'/aircraft/check-request'&&method==='POST'){
      assert.equal(data,messages[0]);
      return {recorded:true,version:row.version};
    }
    if(url===path+'/aircraft'){
      const state={available:true,version:row.version,device_name:'林区一号',message:'状态正常',
        actions:messages.length?['start']:['plan'],plan:messages.length?{distance_m:128,duration_seconds:122,observation_seconds:30}:null};
      if(method==='GET')return state;
      messages.push(data);
      row={...row,version:3};
      if(messages.length===1)throw Error('未收到回执');
      return {...state,version:row.version};
    }
  });
  await h.click('规划航线');
  await h.remount();
  assert.ok(!h.button('核对并重试原请求'));
  await h.click('核对设备请求');
  assert.equal(messages.length,1);
  assert.match(h.container.textContent,/设备请求已登记/);
  assert.deepEqual(Object.keys(JSON.parse(messages[0])).sort(),['action','request_id','step_id','version']);
  assert.ok(h.button('确认起飞'));
  await h.change('textarea','尚未恢复');
  assert.ok(h.button('提交并归档').disabled);
  assert.ok(h.button('确认起飞').matches(':disabled'));
});

test('adding an assessment never overwrites a user note or submits it',async t=>{
  const row={...accepted,current_step_id:'visit',note:'原始判断',coordination:{
    stage:'assess',inventory:'不能相互印证',advice:'待复核',suggestion:'请补充观测'}};
  const h=await mount(t,(url,method)=>url===path&&method==='GET'?row:undefined);
  await h.click('追加至草稿');
  assert.equal(h.find('textarea').value,'原始判断\n请补充观测');
  assert.equal(h.button('追加至草稿'),undefined);
  assert.ok(!h.calls.some(r=>r.method==='POST'));
});

test('task screen shows the responsible role without login identifiers or controls for an unbound device',async t=>{
  const login='internal_service_01';
  const row={...accepted,current_step_id:'visit',coordination:{stage:'dispatch',flight:null},
    history:[{...receipt,username:login,attachment_ids:[]}]};
  const h=await mount(t,url=>url===path?row:url===path+'/aircraft'?{available:false,actions:[]}:undefined,
    {application:{...app,roles:{现场岗:{username:login}}}});
  assert.match(h.container.textContent,/现场岗/);
  assert.match(h.container.textContent,/暂无可用无人机/);
  assert.doesNotMatch(h.container.textContent,/模拟|演练|代填|试用|测试应用|仅在应用内|internal_service|确认起飞|规划航线/);
  assert.equal(h.calls.filter(call=>call.method==='POST').length,0);
});

test('reopening a saved forestry form invalidates old advice on edit and preserves notes typed during review',async t=>{
  const business={...app.businesses[0],sheet:{code:'patrol',fields:[[{key:'zone',label:'小班',required:true}],[]]}};
  const row={...accepted,answers:{zone:'北区'},note:'核对北区',draft_advice:'核对北区'};
  let finish;
  const h=await mount(t,url=>url===path?row:url===path+'/suggestion'?new Promise(resolve=>{finish=resolve;}):undefined,
    {application:{...app,businesses:[business]}});
  await h.change('[aria-label="小班"]','南区');
  assert.equal(h.find('textarea').value,'');
  await h.click('核对并生成建议');
  await h.change('textarea','已联系巡护员');
  await act(async()=>finish({version:2,suggestion:'核对南区'}));
  assert.equal(h.find('textarea').value,'已联系巡护员');
  await h.click('追加至办理意见');
  assert.equal(h.find('textarea').value,'已联系巡护员\n核对南区');
});

test('workspace captions distinguish previous environments without changing routing',async()=>{
  const {workspaceLabels}=await import('../src/industry-display.mjs');
  const rows=[{id:'b',name:'林场 · 行业应用测试'},{id:'a',name:'林场 · 行业应用'},{id:'c',name:'生产管理'}];
  const shown=workspaceLabels(rows);
  assert.deepEqual(shown.map(x=>x.id),['b','a','c']);
  assert.deepEqual(shown.map(x=>x.name),['林场 · 行业应用（2）','林场 · 行业应用（1）','生产管理']);
  assert.equal(rows[0].name,'林场 · 行业应用测试');
});

test('only the initial satellite date can use a dated archive on upstream failure',async t=>{
  const proto=window.HTMLDialogElement.prototype;
  const orig=proto.showModal,close=proto.close;
  proto.showModal=function(){this.open=true;};proto.close=function(){this.open=false;};
  let calls=0;
  const h=await mount(t,url=>url===path?accepted:url===base+'/references'?
    [{source_id:'s',kind:'satellite',provider_id:'imagery',bound:true,available:true,name:'真彩色'}]:undefined,
    {file:async url=>{
      const value=new URL(url,'https://desk.invalid').searchParams.get('date');
      if(++calls!==2)throw Object.assign(Error('读取失败'),{status:502});
      return {blob:async()=>new Blob(['frame'],{type:'image/jpeg'}),headers:new Headers({'X-Image-Date-UTC':value})};
    }});
  t.after(()=>{proto.showModal=orig;proto.close=close;});
  await h.click('公开画面');
  await h.click('查看画面');
  const input=h.find('input[type=date]');
  if(calls===1){ // At the quarter boundary both dates can be identical.
    assert.ok(h.button('重试读取'));
    await h.click('重试读取');
  }else assert.match(h.container.textContent,/历史影像/);
  assert.equal(calls,2);
  assert.ok(h.find('button[aria-label="放大画面"]'),h.find('dialog').textContent);
  await h.change(input,'2020-04-04');
  assert.equal(input.value,'2020-04-04');
  assert.equal(calls,3);
  assert.ok(h.button('重试读取'));
  assert.ok(!h.find('button[aria-label="放大画面"]'));
});

const autoAgent='多模感知智能体';
const autoApp={...app,execution:'agents',businesses:[{...app.businesses[0],steps:[
  {...app.businesses[0].steps[0],role:autoAgent,agent:autoAgent,support_role:'受理岗',condition:null},
  {...app.businesses[0].steps[1],agent:'人工确认'}]}]};
const queued={...task,can_handle:false,automation:{state:'queued',agent:autoAgent,missing:[],message:'等待办理'}};
function stubTimer(t){
  const original=window.setTimeout,clear=window.clearTimeout;
  let poll=null;
  window.setTimeout=(f,delay,...args)=>{
    if(delay!==2500&&delay!==12000)return original(f,delay,...args);
    poll=f;return 999;
  };
  window.clearTimeout=id=>{if(id===999)poll=null;else clear(id);};
  const originalVisibility=Object.getOwnPropertyDescriptor(document,'visibilityState');
  Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});
  t.after(()=>{
    window.setTimeout=original;window.clearTimeout=clear;
    if(originalVisibility)Object.defineProperty(document,'visibilityState',originalVisibility);
    else delete document.visibilityState;
  });
  return {tick:()=>act(async()=>poll()),waiting:()=>!!poll};
}
test('queued work follows the agent into the next human step without exposing debugging fields',async t=>{
  const timer=stubTimer(t);
  let row=queued;
  const h=await mount(t,url=>url===path?row:undefined,{application:autoApp});
  assert.ok(timer.waiting());
  assert.ok(!h.find('textarea')&&!h.button('签收任务'));
  assert.match(h.container.textContent,/等待办理/);
  row={...task,current_step_id:'visit',version:2,history:[{...receipt,agent:autoAgent,attachment_ids:[],
    role:'hidden_runner',username:'internal_name',method:'provider_model'}]};
  await timer.tick();
  assert.ok(h.button('签收任务'));
  assert.match(h.find('.ia-history').textContent,/多模感知智能体/);
  assert.doesNotMatch(h.container.textContent,/hidden_runner|internal_name|provider_model/);
  assert.equal(timer.waiting(),false);
});

test('when agent needs a reading, submit just the missing observation, never a made-up human opinion',async t=>{
  const timer=stubTimer(t), sent=[];
  let row={...queued,can_handle:true,automation:{state:'needs_input',agent:autoAgent,missing:['摄像头结果']},
    coordination:{stage:'observe',inventory:'待补充'}};
  const h=await mount(t,(url,method,body)=>{
    if(url!==path)return;
    if(method==='POST'){
      const request=JSON.parse(body);sent.push(request);
      row=request.action==='accept'?{...row,status:'in_progress',version:2}:{...queued,version:3};
    }
    return row;
  },{application:autoApp});
  assert.match(h.find('.ia-work').textContent,/摄像头结果/);
  await h.click('签收并补充资料');
  assert.equal(timer.waiting(),false);
  assert.ok(h.button('提交补充资料').disabled);
  await h.change('[aria-label="摄像头结果"]','alarm');
  assert.ok(!await h.canLeave());
  await h.click('提交补充资料');
  assert.deepEqual(sent.map(r=>r.action),['accept','advance']);
  assert.equal(sent[1].note,'');assert.deepEqual(sent[1].findings,{camera:'alarm'});
  assert.ok(timer.waiting());
  assert.ok(!h.find('textarea'));
});
test('failed work retries just its current step, paused steps cannot be signed',async t=>{
  let row={...queued,automation:{...queued.automation,state:'failed',can_retry:true,message:'影像读取失败'}};
  const h=await mount(t,(url,method,data)=>{
    if(url!==path)return;
    if(method==='POST'){
      const {request_id,...rest}=JSON.parse(data);assert.ok(request_id);
      assert.deepEqual(rest,{action:'retry',version:1,step_id:'start'});
      row={...queued,version:2,automation:{...queued.automation,state:'paused'}};
    }
    return row;
  },{application:autoApp});
  assert.match(h.find('[role=alert]').textContent,/影像读取失败/);
  await h.click('重新办理');
  assert.match(h.find('.ia-work').textContent,/已暂停/);
  assert.equal(h.find('.ia-work button,.ia-work textarea'),null);
});
async function management(t,request){
  const h=await mount(t,(url,...rest)=>url.startsWith(base+'/tasks?')?{items:[queued]}:request(url,...rest),
    {direct:false,role:'admin',application:autoApp});
  const proto=window.HTMLDialogElement.prototype,show=proto.showModal,close=proto.close;
  proto.showModal=function(){this.open=true;};proto.close=function(){this.open=false;};
  t.after(()=>{proto.showModal=show;proto.close=close;});
  await h.click('智能体管理');
  return h;
}

const summary={enabled:true,reasoning_model_id:null,models:[{name:'DeepSeek',id:'selected-model'}],processed:8,
  queued:3,waiting:2,failed:0,learned:0,automatic_alerts:1,revision:1};
test('only administrators in a connected application can open automation settings',async t=>{
  const h=await mount(t,()=>({items:[queued]}),{direct:false,application:autoApp});
  assert.equal(h.button('智能体管理'),undefined);
  assert.match(h.find('.ia-row').textContent,/等待办理/);
  assert.doesNotMatch(h.find('.ia-row').textContent,/待我签收|等待签收/);
});
test('the operator sees the stored model and state only after saving and rereading; version conflicts recover',async t=>{
  let payload=summary,stale=true;
  const h=await management(t,(url,method,data)=>{
    if(url!==base+'/automation')return;
    if(method==='POST'){
      if(stale){stale=false;payload={...summary,revision:2};throw Object.assign(Error('conflict'),{status:409});}
      const value=JSON.parse(data);
      assert.deepEqual(value,{enabled:false,reasoning_model_id:'selected-model',revision:2});
      payload={...payload,...value,revision:3};
    }
    return payload;
  });
  assert.match(h.find('dialog').textContent,/已办理步骤8/);
  await h.click(h.find('dialog input[type=checkbox]'));
  await h.click('保存设置');
  assert.match(h.find('[role=alert]').textContent,/记录已更新/);
  await h.click('重新读取');
  assert.ok(h.find('dialog input[type=checkbox]').checked);
  await h.change('[aria-label="业务研判"]','selected-model');
  await h.click(h.find('dialog input[type=checkbox]'));
  await h.click('保存设置');
  assert.match(h.find('dialog').textContent,/已保存/);
  await h.click('关闭');await h.click('智能体管理');
  assert.equal(h.find('dialog input[type=checkbox]').checked,false);
  assert.equal(h.find('[aria-label="业务研判"]').value,'selected-model');
});
test('monitoring restricts smoke to fire and saves explicit anomaly audiences for this release',async t=>{
  const data={sources:[{id:'src',name:'监测站'}],extractors:[{id:'det',name:'识别服务'}],
    entities:[{id:'obj',name:'山口'}],grants:[],release_id:'release2',businesses:[
      {key:'fire',name:'火情核查',smoke:true},{key:'patrol',name:'巡护',anomaly:true},
      {key:'wildlife',name:'生物多样性',anomaly:true}]};
  const h=await management(t,(url,method,body)=>{
    if(url===base+'/automation')return summary;
    if(url!==base+'/observation-grants')return;
    if(method==='PUT'){
      const {release_id,...command}=JSON.parse(body);
      assert.equal(release_id,data.release_id);
      assert.deepEqual(command.business_keys,['patrol','wildlife']);
      data.grants=[{...command,available:true,subject:'山口',version:command.version+1}];
      return data.grants[0];
    }
    return data;
  });
  await h.click('监测来源');
  await h.click('添加监测来源');
  for(const [label,value] of [['监测设备','src'],['识别能力','det'],['监测对象','obj']])
    await h.change('[aria-label="'+label+'"]',value);
  assert.match(h.find('.ia-route').textContent,/用于火情核查/);
  await h.change('[aria-label="监测指标"]','anomaly');
  assert.ok(h.button('保存来源').disabled);
  assert.doesNotMatch(h.find('.ia-targets').textContent,/火情核查/);
  await h.click(h.find('.ia-targets label:last-child input'));
  await h.click(h.find('.ia-targets input'));
  await h.click('保存来源');
  assert.match(h.find('.ia-grant').textContent,/用于巡护、生物多样性/);
});
test('monitoring refuses invalid probability thresholds, confirms configuration, and can disable and restore it',async t=>{
  const data={sources:[{id:'src',name:'林区摄像头'}],extractors:[{id:'det',name:'烟雾检测'}],
    entities:[{id:'obj',name:'山口'}],grants:[]};
  const h=await management(t,(url,method,body)=>{
    if(url===base+'/automation')return summary;
    if(url!==base+'/observation-grants')return;
    if(method==='PUT'){
      const command=JSON.parse(body);
      assert.deepEqual(command,{entity_id:'obj',source_id:'src',extractor_id:'det',source:'camera',metric:'smoke_probability',
        threshold:0.74,max_age_seconds:1800,version:data.grants[0]?.version||0,bound:!data.grants[0]?.bound});
      data.grants=[{...command,available:command.bound,subject:'山口',version:command.version+1}];
      return data.grants[0];
    }
    return data;
  });
  await h.click('监测来源');
  await h.click('添加监测来源');
  for(const [label,value] of [['监测设备','src'],['识别能力','det'],['监测对象','obj'],['监测指标','smoke_probability'],
    ['数据有效期','1800'],['告警阈值','1.04']])await h.change('[aria-label="'+label+'"]',value);
  assert.ok(h.button('保存来源').disabled);
  await h.change('[aria-label="告警阈值"]','0');
  assert.ok(h.button('保存来源').disabled);
  await h.change('[aria-label="告警阈值"]','0.74');
  await h.click('保存来源');
  assert.match(h.find('dialog').textContent,/山口.*已启用/);
  await h.click('添加监测来源');
  for(const [label,value] of [['监测设备','src'],['识别能力','det'],['监测对象','obj']])
    await h.change('[aria-label="'+label+'"]',value);
  assert.match(h.find('dialog').textContent,/此来源已绑定/);
  assert.ok(h.button('保存来源').disabled);
  await h.click('取消');
  await h.click('停用');
  assert.match(h.find('dialog').textContent,/已停用/);
  await h.click('启用');
  assert.equal(data.grants[0].version,3);
  assert.match(h.find('dialog').textContent,/已启用/);
});

test('an unavailable advisor does not block pausing or silently select the local rules',async t=>{
  let payload={...summary,reasoning_model_id:'retired',checked_at:'2000-01-01T00:00:00Z'};
  let sent;
  const h=await management(t,(url,method,data)=>{
    if(url!==base+'/automation')return;
    if(method==='POST'){
      sent=JSON.parse(data);
      payload={...payload,...sent,revision:2};
    }
    return payload;
  });
  assert.match(h.find('dialog').textContent,/自动办理服务未响应/);
  await h.click(h.find('dialog input[type=checkbox]'));
  await h.click('保存设置');
  assert.deepEqual(sent,{enabled:false,revision:1});
  assert.match(h.find('dialog').textContent,/已保存/);
  assert.equal(h.find('[aria-label="业务研判"]').value,'retired');
  assert.doesNotMatch(h.find('dialog').textContent,/自动办理服务未响应/);
  await h.click(h.find('dialog input[type=checkbox]'));
  assert.ok(h.button('保存设置').disabled);
  await h.change('[aria-label="业务研判"]','selected-model');
  assert.equal(h.button('保存设置').disabled,false);
});

test('alarm origin uses the business clock and keeps the original review separate from the latest advice',async t=>{
  const row={...task,current_step_id:'visit',title:'疑似烟雾 · 一号站点',
    description:'传感器：烟雾浓度 73，阈值 50 · 2026-12-14T22:45:31.144487-08:00',
    history:[{...receipt,agent:'数据管理智能体',note:'待复核。\n原核查记录　此前未发现异常。\n建议复查位置。\n关联对象 1 个，资料缺口 0 处，冲突 0 处。',attachment_ids:[]}]};
  const h=await mount(t,url=>url===path?row:undefined,{application:autoApp});
  const record=h.find('.ia-history');
  assert.match(record.textContent,/传感器：烟雾浓度 73，阈值 50/);
  assert.match(record.textContent,/观测时间.*2026.*12.*15.*14:45:31/);
  assert.doesNotMatch(record.textContent,/T22:45|144487/);
  assert.match(record.querySelector('details').textContent,/此前未发现异常/);
  assert.doesNotMatch(record.querySelector('details').textContent,/建议复查位置/);
  assert.match(record.textContent,/待复核。.*建议复查位置。/s);
  assert.match(record.textContent,/档案内冲突 0 处/);
});

test('dispatcher can refresh the supplementary view without losing a draft or sending an aircraft command',async t=>{
  const row={...accepted,current_step_id:'visit',coordination:{stage:'dispatch',flight:null}};
  let reads=0,actions=0;
  const h=await mount(t,(url,method)=>{
    if(url===path&&method==='GET')return row;
    if(url===path+'/aircraft'){
      if(method!=='GET'){actions++;throw Error();}
      return {available:false,actions:[],version:row.version,supplement:++reads===1?
        {title:'优先核对摄像头，安排人员到场',choice:'camera',camera:'林班西侧摄像头',
         reason:'同一地块近 3 分钟有摄像头报告异常。',
         evidence:[{name:'林班西侧摄像头',at:'2026-12-15T03:08:00Z',text:'摄像头：烟雾分值 0.85'}]}:
        {title:'优先安排人员现场核查',choice:'field',reason:'暂无其他摄像头佐证。',evidence:[]}};
    }
  });
  const card=()=>h.find('.ia-coordination').textContent;
  assert.match(card(),/林班西侧摄像头/);
  assert.match(card(),/0\.85/);
  assert.match(card(),/11:08/);
  assert.equal(h.button('确认起飞'),undefined);
  await h.change('textarea','现场核查正在安排');
  await h.click('重新核对');
  assert.match(card(),/优先安排人员/);
  assert.doesNotMatch(card(),/林班西侧摄像头/);
  assert.equal(h.find('textarea').value,'现场核查正在安排');
  assert.equal(actions,0);
});

test('returning to dispatch drops stale evidence and rejects an older step version',async t=>{
  const row={...accepted,current_step_id:'visit',coordination:{stage:'dispatch',flight:null}};
  let reads=0;
  const h=await mount(t,url=>{
    if(url===path)return row;
    if(url===path+'/aircraft')return {available:false,actions:[],version:row.version-(reads++),
      supplement:{choice:'camera',title:'核对摄像头',reason:'请核实机位',evidence:[]}};
  });
  const card=()=>h.find('.ia-coordination').textContent;
  assert.match(card(),/核对摄像头/);
  await act(async()=>{window.dispatchEvent(new window.Event('focus'));});
  assert.match(card(),/无法核对观测和设备/);
  assert.doesNotMatch(card(),/核对摄像头/);
  assert.equal(reads,2);
});

test('a historical review keeps the signed step and displays its evidence beside the decision',async t=>{
  const pinned=structuredClone(app),current=structuredClone(app);
  Object.assign(pinned,{has_history:true,release_number:1});
  Object.assign(current,{has_history:true,release_number:2});
  Object.assign(pinned.businesses[0].steps[1],{
    name:'独立复核',agent:'人工确认',independent_review:true,photo_required:true});
  current.businesses[0].steps.pop();
  const row={...accepted,task_app:pinned,release_number:1,current_step_id:'visit',history:[receipt]};
  const h=await mount(t,url=>url===path?row:null,{actor:'second',application:current});
  assert.match(h.container.textContent,/第 1 版/);
  assert.match(h.find('.ia-review-basis').textContent,/需实地复查/);
  assert.match(h.find('.ia-work').textContent,/独立复核/);
  assert.match(h.find('.ia-work').textContent,/必填/);
  await h.change('textarea','还需补充照片');
  assert.ok(h.button('提交并归档').disabled);
});

function independentReview(){
  const application=structuredClone(app);
  application.execution='agents';
  Object.assign(application.businesses[0].steps[1],{name:'独立复核',agent:'人工确认',independent_review:true,output:'审核意见'});
  const review={...accepted,version:4,current_step_id:'visit',history:[receipt],return_to:{name:'核对来源',role:'受理岗'}};
  const reason='补拍一张能看到水尺刻度的照片。';
  const rejection={step_id:'visit',role:'现场岗',username:'乙',accepted_at:at,completed_at:at,
    note:reason,condition_met:null,attachment_ids:[],returned_to:'start'};
  const reopened={...task,version:5,history:[receipt,rejection]};
  return {application,review,reason,reopened};
}

test('independent review returns with an explicit reason only, preserving edits, cancellation and an uncertain receipt',async t=>{
  const {application,review,reason,reopened}=independentReview();
  let row=review;
  const submissions=[];
  const h=await mount(t,(url,method,body)=>{
    if(url!==path)return;
    if(method==='GET')return row;
    submissions.push(body);
    row={...reopened,can_handle:false};
    if(submissions.length===1)throw Error('回执丢失');
    return row;
  },{actor:'second',application});
  await h.click('退回补证');
  assert.match(h.find('.ia-confirm-return').textContent,/受理岗.*核对来源/);
  assert.ok(h.button('确认退回').disabled);
  await h.change('textarea','   ');
  assert.ok(h.button('确认退回').disabled);
  await h.change('textarea',reason);
  await h.click('取消');
  assert.equal(h.find('textarea').value,reason);
  assert.equal(await h.canLeave(),false);
  await h.remount();
  await h.click('退回补证');
  assert.equal(h.find('textarea[aria-label=退回原因]').value,reason);
  assert.equal(submissions.length,0);
  await h.click('确认退回');
  const body=JSON.parse(submissions[0]);
  assert.match(body.request_id,/^[a-f0-9-]{36}$/);
  assert.deepEqual(body,{action:'return',request_id:body.request_id,version:4,step_id:'visit',note:reason});
  assert.equal(await h.canLeave(),false);
  await h.remount();
  await h.click('核对并重试原请求');
  assert.equal(submissions.length,2);
  assert.equal(submissions[0],submissions[1]);
  assert.equal(await h.canLeave(),true);
  assert.match(h.find('.ia-notice').textContent,/已退回给.*受理岗/);
  assert.equal(h.button('退回补证'),undefined);
  assert.equal(h.button('签收补证任务'),undefined);
  assert.equal(h.find('.ia-return-note p').textContent,reason);
  assert.ok(h.find('.ia-review-basis .ia-thumb'));
  assert.doesNotMatch(h.find('.handling-path').textContent,/✓/);
  assert.match(h.find('.ia-history article').textContent,/独立复核.*退回补证.*核对来源/);
  assert.doesNotMatch(h.find('.ia-history article').textContent,/完成/);
});

test('an attached review photo and a saved branch cannot be silently discarded on return',async t=>{
  const {application,review,reason}=independentReview();
  application.businesses[0].steps[1].condition='确认无误';
  let row={...review,condition_met:false,attachment_ids:[crypto.randomUUID()]};
  const h=await mount(t,(url,method,body)=>{
    if(url!==path)return;
    if(method==='GET')return row;
    const cmd=JSON.parse(body);
    if(cmd.action==='save')return row={...row,note:cmd.note,condition_met:cmd.condition_met,attachment_ids:cmd.attachment_ids,version:5};
  },{actor:'second',application});
  await h.change('textarea',reason);
  await h.click('退回补证');
  assert.ok(h.button('确认退回').disabled);
  assert.match(h.find('[role=alert]').textContent,/照片/);
  await h.click('取消');
  assert.equal(h.find('textarea').value,reason);
  assert.ok(h.find('.ia-file-row .ia-thumb'));
  await h.click('移除');
  await h.click('退回补证');
  assert.ok(h.button('确认退回').disabled);
  assert.match(h.find('[role=alert]').textContent,/条件/);
  await h.click('取消');
  await h.change('select','');
  await h.click('退回补证');
  assert.ok(h.button('确认退回').disabled);
  assert.match(h.find('[role=alert]').textContent,/保存草稿/);
  await h.click('取消');
  assert.equal(h.calls.filter(c=>c.method==='POST').length,0);
  await h.click('保存草稿');
  assert.deepEqual(row.attachment_ids,[]);
  assert.equal(row.condition_met,null);
  await h.click('退回补证');
  assert.equal(h.button('确认退回').disabled,false);
  assert.equal(h.find('textarea').value,reason);
});

test('reopened work shows prior evidence, routes correction to the reviewer and counts completed steps once',async t=>{
  const {application,reason,reopened}=independentReview();
  const corrected={...receipt,note:'已补充水尺照片',attachment_ids:[crypto.randomUUID()]};
  const passed={step_id:'visit',role:'现场岗',username:'乙',accepted_at:at,completed_at:at,
    note:'水尺清晰可读，同意归档。',attachment_ids:[]};
  let row=reopened;
  const h=await mount(t,(url,method,body)=>{
    if(url!==path)return;
    if(method==='GET')return row;
    const cmd=JSON.parse(body);
    if(cmd.action==='accept')return row={...row,accepted_at:at,status:'in_progress',version:6};
    if(cmd.action==='advance'&&cmd.condition_met===true)return row={...row,can_handle:false,accepted_at:null,status:'pending',
      current_step_id:'visit',version:7,history:[...row.history,corrected]};
  },{application});
  assert.equal(h.find('.ia-return-note p').textContent,reason);
  assert.ok(h.find('[aria-label=上次提交的材料] .ia-thumb'));
  await h.click('签收补证任务');
  assert.equal(h.button('退回补证'),undefined);
  assert.equal(h.find('textarea').value,'');
  await h.change('textarea',corrected.note);
  await h.change('select','false');
  assert.ok(h.button('交回审核').disabled);
  assert.match(h.find('[role=alert]').textContent,/交回现场岗/);
  await h.change('select','true');
  await h.click('交回审核');
  assert.equal(h.find('.ia-return-note'),null);
  assert.match(h.find('[aria-label=待审核材料]').textContent,/已补充水尺照片/);
  assert.doesNotMatch(h.find('[aria-label=待审核材料]').textContent,/需实地复查/);
  assert.equal(h.find('.handling-path').textContent.match(/✓/g).length,1);
  row={...row,status:'completed',current_step_id:null,version:9,history:[...row.history,passed]};
  await h.remount();
  assert.equal(h.find('.handling-path').textContent.match(/✓/g).length,2);
  assert.match(h.find('.ia-work').textContent,/已完成 2 个步骤/);
  assert.match(h.find('.ia-history').textContent,/同意归档.*已补充水尺照片.*退回补证.*需实地复查/);
});

const emergencyApp={...app,execution:'agents',release_id:'release',coordination:{survey:{start:'dispatch',visit:'decide'}},
  businesses:[{...app.businesses[0],sheet:{code:'smoke',fields:[[],[]],topic:'火情核查',group:'防火与灾害'},
    steps:app.businesses[0].steps.map((s,i)=>({...s,name:i?'复核归档':'派发核查',agent:'人工确认',condition:''}))}]};
const due={role:'值班员',stage:'dispatch',waiting:true,escalated:false,deadline_at:'2025-01-01T00:02:00Z',
  reports:[],timeline:[{role:'值班员',at,label:'签收超时'}]};
const fire={...task,title:'一号林班疑似烟雾',current_step_name:'派发核查',alert:due,coordination:{stage:'dispatch'}};
const emptyAlerts={items:[],total:0};
const alertsPath=base+'/alerts';
const observation={source:'摄像头',verdict:'alarm',summary:'烟雾分值 0.93',observed_at:at,daily:true,received:true,triggered:true,mode:'人工启动'};
const evidence={items:[observation],total:1,token:'a'.repeat(64),conflict:true,changed:false,message:'观测结果不一致。'};
const decision={...accepted,current_step_id:'visit',incident_evidence:evidence,
  alert:{...due,waiting:false,stage:'decide',acknowledged_at:at},coordination:{stage:'decide',advice:'待核对'}};

test('late alarms reach a busy officer without losing a partially written report',async t=>{
  const next={...fire,title:'再次报警 · 南坡',alert:{...due,started_at:at}};
  let feed=emptyAlerts;
  const h=await mount(t,url=>{
    if(url===alertsPath)return feed;
    if(url===path)return {...next,incident_evidence:evidence};
    if(url.startsWith(base+'/tasks?'))return {items:[],more:false};
  },{application:emergencyApp,direct:false});
  await h.click('发起任务');
  await h.change('.ia-new textarea','北坡的烟向东移动');
  feed={items:[next],total:1,recent:next};
  const refresh=()=>act(async()=>window.dispatchEvent(new window.Event('focus')));
  await refresh();
  assert.match(h.find('.ia-arrival').textContent,/再次报警 · 南坡/);
  await h.click('稍后');
  await refresh();
  assert.equal(h.find('.ia-arrival'),null);
  next.alert.escalated=true;
  await refresh();
  assert.match(h.find('.ia-arrival').textContent,/告警升级/);
  await h.click('查看告警');
  assert.match(h.find('.ia-case').textContent,/再次报警 · 南坡/);
  await h.click('返回任务清单');
  await h.remount();
  await h.click('发起任务');
  assert.equal(h.find('.ia-new textarea').value,'北坡的烟向东移动');
  const proto=Object.getPrototypeOf(sessionStorage),original=proto.setItem;
  try{
    proto.setItem=()=>{throw Error('Storage full');};
    await h.change('.ia-new textarea','已到现场，正在核对');
    await h.click(h.find('.ia-alert-toggle'));
    await h.click(h.find('.ia-alert-item'));
    assert.match(h.find('.ia-warn').textContent,/暂存失败/);
    await h.click('继续填写');
    assert.equal(h.find('.ia-new textarea').value,'已到现场，正在核对');
  }finally{proto.setItem=original;}
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('two simultaneous arrivals stay within reach without duplicating pending cards',async t=>{
  const items=Array.from({length:22},(_,i)=>({...fire,id:'alarm'+i,title:'林区告警'+i}));
  const recent=items[21],also_pending=items[20];
  const h=await mount(t,url=>{
    if(url===alertsPath)return {items:items.slice(0,20),total:22,recent,also_pending,offset:0,more:true};
    if(url===alertsPath+'?offset=20')return {items:items.slice(20),total:22,recent,also_pending,offset:20,more:false};
    if(url.startsWith(base+'/tasks?'))return {items:[],more:false};
  },{application:emergencyApp,direct:false});
  const titles=()=>[...h.container.querySelectorAll('.ia-alert-item b')].map(node=>node.textContent);
  assert.deepEqual(titles(),[recent.title,also_pending.title,...items.slice(0,20).map(item=>item.title)]);
  await h.click(h.find('.ia-alert-pages button:last-child'));
  assert.deepEqual(titles(),[recent.title,also_pending.title]);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('alarm queue includes latest when full and pages through all pending cases',async t=>{
  const items=Array.from({length:21},(_,i)=>({...fire,id:'alarm'+i,title:'火情'+i}));
  const recent=items[20];
  const h=await mount(t,url=>{
    if(url===alertsPath)return {items:items.slice(0,20),total:21,recent,offset:0,more:true};
    if(url===alertsPath+'?offset=20')return {items:[recent],total:21,recent,offset:20,more:false};
    if(url.startsWith(base+'/tasks?'))return {items:[],more:false};
  },{application:emergencyApp,direct:false});
  assert.match(h.find('.ia-latest').textContent,/火情20/);
  await h.click(h.find('.ia-alert-pages button:last-child'));
  assert.equal(h.container.querySelectorAll('.ia-alert-item').length,1);
  assert.match(h.find('.ia-alert-item').textContent,/火情20/);
  await h.click(h.find('.ia-alert-pages button:first-child'));
  assert.match(h.find('.ia-alert-pages').textContent,/1–20/);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('floating incident tray distinguishes overdue from escalated and opens the chosen event',async t=>{
  const second={...fire,id:crypto.randomUUID(),title:'二号林班疑似烟雾',alert:{...due,escalated:true,escalated_to:'工作区管理员'}};
  const h=await mount(t,url=>{
    if(url===alertsPath)return {items:[second,fire],total:2};
    if(url.startsWith(base+'/tasks?'))return {items:[second,fire],more:false};
    if(url===path)return {...fire,incident_evidence:evidence};
  },{application:emergencyApp,direct:false});
  assert.match(h.find('.ia-inbox').textContent,/已升级至工作区管理员/);
  assert.match(h.find('.ia-inbox').textContent,/签收超时/);
  await h.click(h.find('[aria-label="收起紧急告警"]'));
  assert.equal(h.find('.ia-inbox'),null);
  await h.click(h.find('.ia-alert-toggle'));
  await h.click(h.container.querySelectorAll('.ia-alert-item')[1]);
  assert.match(h.find('.ia-case').textContent,/一号林班疑似烟雾/);
  assert.match(h.find('.ia-incident-trail').textContent,/签收超时/);
  assert.equal(h.find('.ia-inbox'),null);
  assert.ok(h.button('签收任务').compareDocumentPosition(h.find('.ia-incident-evidence')) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('manual smoke report is urgent, linked to the returned incident and shown on reopening',async t=>{
  const reports=[{title:'林缘白烟',note:'自西向东移动',at}];
  const h=await mount(t,(url,method,data)=>{
    if(url===alertsPath)return emptyAlerts;
    if(url.startsWith(base+'/tasks?'))return {items:[],more:false};
    if(url===base+'/tasks'&&method==='POST'){
      const body=JSON.parse(data);
      assert.equal(body.urgent,true);
      assert.equal(body.coordinated,true);
      assert.equal(body.description,reports[0].note);
      return {...fire,report_added:true};
    }
    if(url===path)return {...fire,alert:{...due,reports}};
  },{application:emergencyApp,direct:false});
  await h.click('发起任务');
  await h.change('.ia-new input[maxlength="300"]',reports[0].title);
  await h.change(h.container.querySelectorAll('.ia-new input[maxlength="300"]')[1],fire.subject);
  await h.change('.ia-new textarea',reports[0].note);
  await h.click('发起并查看');
  assert.match(h.find('.ia-notice').textContent,/已补入当前事件/);
  await h.remount();
  assert.match(h.find('.ia-incident-evidence').textContent,/自西向东移动/);
  assert.equal(h.calls.filter(c=>c.method==='POST').length,1);
});

test('manual report locations stay with authorized photos and corrections take precedence',async t=>{
  const reports=[
    {title:'山脚',at,hint_region:[.06,.1,.2,.21]},
    {title:'林缘',at,hint_frame:photo,hint_region:[.8,.1,.2,.21]},
    {title:'北坡',at,hint_frame:id,hint_region:[.72,.1,.92,.21],hint_corrected:true,hint_region_changed:true}
  ];
  const h=await mount(t,url=>{
    if(url===alertsPath)return emptyAlerts;
    if(url===path)return {...fire,alert:{...due,reports}};
  },{application:emergencyApp});
  const [hidden,invalid,changed]=h.container.querySelectorAll('.ia-incident-evidence .ia-report');
  assert.deepEqual(h.photos,[path+'/reports/'+photo+'/photo',path+'/reports/'+id+'/photo']);
  assert.equal(hidden.querySelector('.ia-photo'),null);
  assert.ok(invalid.querySelector('.ia-thumb img'));
  assert.equal(invalid.querySelector('.ia-photo-zone'),null);
  assert.equal(changed.querySelector('.ia-photo-zone').textContent,'上报时位置 · 画面右上方');
  assert.match(changed.textContent,/有烟判断已更正/);
  assert.doesNotMatch(changed.textContent,/烟羽标记已变更/);
});

test('unconfirmed aircraft receipt allows explicit field dispatch without another device request',async t=>{
  let row={...fire,status:'in_progress',version:2,accepted_at:at,alert:{...due,waiting:false}};
  const h=await mount(t,(url,method,data)=>{
    if(url===alertsPath)return emptyAlerts;
    if(url===path+'/aircraft'&&method==='GET')return {version:2,can_continue_field:true,available:false,actions:[]};
    if(url!==path)return;
    if(method==='POST'){
      const submission=JSON.parse(data);
      assert.equal(submission.continue_field,true);
      assert.equal(submission.note,'西侧步道核查');
      assert.equal(submission.action,'advance');
      row={...decision,version:3};
    }
    return row;
  },{application:emergencyApp});
  await h.change('textarea','西侧步道核查');
  assert.ok(h.button('提交并交接').disabled);
  await h.click(h.find('.ia-work .ia-option input'));
  await h.click('确认派人核查');
  assert.deepEqual(h.calls.filter(r=>r.method==='POST').map(r=>r.url),[path]);
  assert.equal(h.find('.ia-work h3').textContent,'复核归档');
});

test('decision rechecks stale evidence without replacing a draft or replaying a stale submission',async t=>{
  let row=decision;
  const posts=[];
  const h=await mount(t,(url,method,data)=>{
    if(url===alertsPath)return emptyAlerts;
    if(url!==path)return;
    if(method==='POST'){
      const submission=JSON.parse(data);
      posts.push(submission);
      if(posts.length===1){
        row={...decision,incident_evidence:{...evidence,token:'b'.repeat(64),changed:true,
          items:[{...observation,summary:'烟雾分值 0.96'}]},coordination:{stage:'decide',advice:'观测已变化'}};
        throw Object.assign(Error('请刷新核对'),{status:409});
      }
      row={...row,status:'completed',current_step_id:null,version:3,coordination:{stage:'archived'},history:[receipt]};
    }
    return row;
  },{application:emergencyApp});
  assert.match(h.find('.ia-incident-evidence').textContent,/摄像头.*烟雾分值 0.93.*人工启动.*已纳入每日汇总/);
  assert.doesNotMatch(h.container.textContent,/a{64}/);
  await h.change('textarea','核对现场后处置');
  assert.ok(h.button('提交并归档').disabled);
  await h.click(h.find('.ia-incident-evidence input'));
  await h.click('提交并归档');
  assert.equal(posts[0].evidence_token,evidence.token);
  assert.ok(h.button('提交并归档').disabled);
  await h.click('刷新材料');
  assert.match(h.find('.ia-incident-evidence').textContent,/0\.96/);
  assert.match(h.find('.ia-coordination').textContent,/观测已变化/);
  assert.equal(h.find('textarea').value,posts[0].note);
  assert.ok(h.button('提交并归档').disabled);
  assert.equal(posts.length,1);
  await h.click(h.find('.ia-incident-evidence input'));
  await h.click('提交并归档');
  assert.equal(posts[1].evidence_token,'b'.repeat(64));
  assert.notEqual(posts[0].request_id,posts[1].request_id);
  assert.ok(h.find('.ia-done'));
});

test('receipt check is read back before unlocking archive; failure, retry and note recovery remain independent',async t=>{
  let checks=0;
  let row={...decision,aircraft_review:{pending:true,can_reconcile:true,message:'设备回执待核对'}};
  const h=await mount(t,(url,method,data)=>{
    if(url===alertsPath)return emptyAlerts;
    if(url===path&&method==='GET')return row;
    if(url===path+'/aircraft/reconcile'&&method==='POST'){
      assert.equal(data,'{}');
      if(++checks===1)throw Object.assign(Error('失败'),{status:409,detail:'仍未取得回执'});
      row={...row,aircraft_review:{pending:false,can_reconcile:false,message:'设备回执已核对'}};
      return row.aircraft_review;
    }
  },{application:emergencyApp,role:'admin'});
  await h.change('textarea','原处置决定');
  await h.click(h.find('.ia-incident-evidence input'));
  assert.ok(h.button('提交并归档').disabled);
  await h.click('核对设备回执');
  assert.match(h.find('.ia-work').textContent,/仍未取得回执/);
  await h.click('核对设备回执');
  assert.match(h.find('.ia-work').textContent,/设备回执已核对/);
  assert.equal(h.find('textarea').value,'原处置决定');
  await h.click(h.find('.ia-incident-evidence input'));
  assert.ok(!h.button('提交并归档').disabled);
  assert.equal(checks,2);
  assert.ok(h.calls.every(r=>r.method==='GET'||r.url===path+'/aircraft/reconcile'));
});

test('background observation change asks for review before replacing evidence, preserving the draft',async t=>{
  const original=window.setTimeout,clear=window.clearTimeout;
  const callbacks=new Map();
  let next=1000;
  window.setTimeout=(f,delay,...args)=>{
    if(delay!==10000)return original(f,delay,...args);
    callbacks.set(++next,f);
    return next;
  };
  window.clearTimeout=id=>{if(!callbacks.delete(id))clear(id);};
  t.after(()=>{window.setTimeout=original;window.clearTimeout=clear;});
  let row=decision;
  const h=await mount(t,url=>url===alertsPath?emptyAlerts:url===path?row:undefined,{application:emergencyApp});
  await h.change('textarea','原处置意见');
  await h.click(h.find('.ia-incident-evidence input'));
  assert.equal(h.button('提交并归档').disabled,false);
  row={...row,incident_evidence:{...evidence,changed:true,token:'c'.repeat(64),
    items:[{...observation,summary:'烟雾分值 0.97'}]}};
  await act(async()=>{await Promise.all(Array.from(callbacks.values(),f=>f()));});
  assert.match(h.find('.ia-incident-evidence').textContent,/观测已更新.*0\.93/);
  assert.ok(h.button('提交并归档').disabled);
  await h.click('刷新材料');
  assert.match(h.find('.ia-incident-evidence').textContent,/0\.97/);
  assert.equal(h.find('textarea').value,'原处置意见');
  assert.ok(!h.find('.ia-incident-evidence input').checked&&h.button('提交并归档').disabled);
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('failed aircraft request can be checked after transport failure and stale read, then field team dispatched',async t=>{
  let row={...fire,status:'in_progress',version:2,accepted_at:at,alert:{...due,waiting:false}};
  let checks=0,command=null;
  const h=await mount(t,(url,method,data)=>{
    if(url===alertsPath)return emptyAlerts;
    if(url===path+'/aircraft'){
      if(method==='GET')return checks?{available:false,actions:[],version:2}:
        {available:true,actions:['plan'],device_name:'一号机',version:2};
      command=data;
      throw Object.assign(Error('未收到回执'),{status:503});
    }
    if(url===path+'/aircraft/check-request'&&method==='POST'){
      assert.equal(data,command);
      if(++checks===1)throw Error();
      if(checks===2)throw Object.assign(Error('已撤权'),{status:403});
      return {recorded:false,version:2};
    }
    if(url!==path)return;
    if(method==='POST'){
      const submission=JSON.parse(data);
      assert.equal(submission.continue_field,true);
      assert.equal(submission.note,'林缘复查');
      row={...decision,version:3};
    }
    return checks===3?{...row,version:1}:row;
  },{application:emergencyApp});
  await h.click('规划航线');
  const key='ia:scope:first:a:request';
  assert.ok(sessionStorage.getItem(key));
  const draftKey=JSON.parse(sessionStorage.getItem(key)).clearKey;
  sessionStorage.setItem(draftKey,JSON.stringify({note:'林缘复查',condition_met:null,attachment_ids:[],findings:{}}));
  for(let n=1;n<=3;n++){
    await h.click('核对设备请求');
    assert.ok(sessionStorage.getItem(key));
    assert.ok(h.button('核对设备请求'));
    if(n===2)assert.equal(h.find('.ia-case'),null);
  }
  await h.click('核对设备请求');
  assert.equal(sessionStorage.getItem(key),null);
  assert.match(h.container.textContent,/设备请求未登记，已终止/);
  assert.equal(h.find('textarea').value,'林缘复查');
  await h.click(h.find('.ia-work .ia-option input'));
  await h.click('确认派人核查');
  assert.equal(h.find('.ia-work h3').textContent,'复核归档');
  assert.equal(h.calls.filter(c=>c.url===path+'/aircraft'&&c.method==='POST').length,1);
});

test('operation checks separate receipt freshness from automatic processing and open the pending task',async t=>{
  let unavailable=true;
  const h=await management(t,url=>{
    if(url===base+'/automation')return summary;
    if(url===path)return queued;
    if(url===base+'/operations'){
      if(unavailable)throw Error('连接中断');
      return {release:2,checked_at:at,worker:'late',heartbeat_at:at,model:'local',source_valid:true,
        feeds:[{subject:'东岭',state:'missing',source:'sensor',smoke:true}],
        staff:{roles:3,people:1,owner_valid:true,admins:1,dispatch:true,independent:0,inactive:[]},
        activity:{created:1,closed:0,open_count:1,smoke_count:1,received:0,escalated:0,median_seconds:null,
          items:[{id,title:'东岭烟点',step:'现场核查',status:'overdue',role:'巡护员',since:at}]}};
    }
  });
  await h.click('运行检查');
  assert.match(h.find('dialog').textContent,/读取失败/);
  unavailable=false;
  await h.click('重新读取');
  const text=h.find('dialog').textContent;
  assert.doesNotMatch(text,/授权失效/);
  for(const expected of ['3 分钟未响应','有效期内无可用数据','另一名管理员','签收超时','签收耗时中位数 —']){
    assert.ok(text.includes(expected),expected);
  }
  assert.ok(!text.includes(id));
  await h.click(h.find('.ia-op-task'));
  assert.equal(h.find('dialog'),null);
  assert.ok(h.find('.ia-work'));
});

test('role handover confirms the scope, reuses a lost receipt and survives reopening',async t=>{
  const duty={role:'巡护员',name:'hidden_user',versions:[1,2],token:'f'.repeat(64),open:2,accepted:1,
    tasks:['东岭巡查','南湖巡查']};
  let payload={duties:[duty],members:[{id:'new',name:'陈松',role:'operator'}],actor:'admin',
    blockers:['监测来源'],recent:[]};
  const requests=[];
  const h=await management(t,(url,method,data)=>{
    if(url===base+'/automation')return summary;
    if(url!==base+'/handovers')return;
    if(method!=='POST')return payload;
    const body=JSON.parse(data);
    requests.push(body);
    payload={duties:[],members:[],blockers:[],recent:[{...body,before:duty.name,after:'陈松',at,approver:'陈莉'}]};
    if(requests.length===1)throw Error('连接中断');
    return {saved:true,reopened:1};
  });
  await h.click('岗位交接');
  assert.match(h.find('dialog').textContent,/请先停用监测来源/);
  assert.equal(h.button('核对交接'),undefined);
  payload.blockers=[];
  await h.click(h.find('dialog .ia-grant').previousElementSibling.querySelector('button'));
  assert.match(h.find('dialog').textContent,/需重新签收 1 件/);
  assert.doesNotMatch(h.find('dialog').textContent,/hidden_user/);
  await h.change('[aria-label=接手人]','new');
  await h.change('dialog textarea','原巡护员已调岗');
  await h.click('核对交接');
  await h.click('返回修改');
  assert.equal(h.find('dialog textarea').value,'原巡护员已调岗');
  assert.equal(requests.length,0);
  await h.click('核对交接');
  await h.click('确认交接');
  assert.match(h.find('dialog').textContent,/暂时无法核对交接结果/);
  await h.click('确认交接');
  assert.deepEqual(requests[0],requests[1]);
  assert.equal(requests[0].token,duty.token);
  assert.equal(requests[0].to,'new');
  assert.match(h.find('dialog').textContent,/巡护员已交给陈松/);
  await h.click('关闭');await h.click('智能体管理');await h.click('岗位交接');
  assert.match(h.find('dialog [aria-label=最近交接]').textContent,/原巡护员已调岗/);
  assert.doesNotMatch(h.find('dialog').textContent,/hidden_user/);
});

test('event location, assistant thread and work record follow the same task',async t=>{
  const other={...task,id:crypto.randomUUID(),title:'东岸复测',subject:'二号站点',urgent:false};
  const items=[task,other].map((row,i)=>({...row,current_step_name:'核对来源',boundary:[],
    point:i?{lon:117.3,lat:25,revision:1,reason:'实地测量'}:null}));
  const modal=window.HTMLDialogElement.prototype,show=modal.showModal,close=modal.close;
  modal.showModal=function(){this.open=true;};modal.close=function(){this.open=false;};
  t.after(()=>{modal.showModal=show;modal.close=close;});
  const log=[],selected=base+'/tasks/'+other.id;
  const h=await mount(t,(url,method,body)=>{
    if(url.startsWith(base+'/tasks?'))return {items};
    if(url.startsWith(base+'/situation?'))return {items,maps:[]};
    if(url===path+'/conversation')return [];
    if(url===selected)return other;
    if(url!==selected+'/conversation')return;
    if(method==='POST'){
      const q=JSON.parse(body);
      log.push({...q,at,id:q.request_id,answer:{state:'待签收',lines:['核对水位读数。'],version:1}});
      throw Error('未收到答复');
    }
    return log;
  },{application:{...app,execution:'agents'},direct:false});
  await h.click('态势地图');
  assert.equal(h.find('.fx-map [aria-label="定位核对变动"]'),null);
  await act(async()=>h.find('[aria-label="定位东岸复测"]').dispatchEvent(new window.MouseEvent('click',{bubbles:true})));
  assert.match(h.find('.fx-info').textContent,/实地测量/);
  await h.click(h.find('.fx-bar button:nth-child(2)'));
  await h.click('下一步怎么做');
  assert.match(h.find('.fx-chat').textContent,/未收到答复/);
  await h.click('关闭');
  await h.click('业务助手');
  assert.doesNotMatch(h.find('.fx-chat').textContent,/核对水位读数/);
  await h.change('.fx-list select',other.id);
  assert.match(h.find('.fx-chat').textContent,/核对水位读数/);
  await h.click('全屏');
  assert.ok(h.find('.fx-scene.fx-large'));
  await h.click('还原');
  await h.click(h.find('.fx-open'));
  assert.match(h.find('.ia-case h2').textContent,/东岸复测/);
});

test('distinguish corroborating heat and weather from independent smoke alarms',async t=>{
  const row={...decision,incident_evidence:{...evidence,conflict:false,message:'',
    fusion:{title:'多类观测提示异常，请优先核查',sources:['卫星热异常','烟雾传感器'],reasons:['同期有低湿或较强风记录']},
    items:[observation,{source:'火场气象',verdict:'unknown',use:'气象参考',summary:'湿度 24%',observed_at:at},
      {source:'卫星热红外',verdict:'unknown',use:'热源线索',summary:'连续 3 次热异常',observed_at:at}],total:3}};
  const h=await mount(t,url=>url===alertsPath?emptyAlerts:url===path?row:undefined,{application:emergencyApp});
  const info=h.find('.ia-incident-evidence').textContent;
  assert.match(info,/卫星热异常、烟雾传感器/);
  assert.match(info,/同期有低湿/);
  assert.match(info,/气象参考/);
  assert.match(info,/热源线索/);
  assert.doesNotMatch(info,/无法核实/);
});

const bellFocus=()=>act(async()=>window.dispatchEvent(new window.Event('focus')));
const dispatchNotice={...fire,alert:{...due,started_at:at}};
const noticeList=item=>({items:[item],total:1,recent:item});

test('a visible desk checks for alerts sooner and returns to the slower rate when hidden',async t=>{
  const previous=Object.getOwnPropertyDescriptor(document,'visibilityState');
  let state='visible',checks=0;
  Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>state});
  const schedule=window.setTimeout,clear=window.clearTimeout,timers=new Map();
  let id=63001;
  window.setTimeout=(fn,ms,...args)=>{
    if(ms!==3000&&ms!==10000)return schedule(fn,ms,...args);
    timers.set(++id,{fn,ms});return id;
  };
  window.clearTimeout=key=>{if(!timers.delete(key))clear(key);};
  t.after(()=>{
    window.setTimeout=schedule;window.clearTimeout=clear;
    if(previous)Object.defineProperty(document,'visibilityState',previous);
    else delete document.visibilityState;
  });
  const h=await mount(t,url=>{
    if(url===alertsPath)return ++checks===1?emptyAlerts:noticeList(dispatchNotice);
    if(url===path)return decision;
  },{application:emergencyApp});
  assert.equal(checks,1);
  const fast=[...timers].filter(([,timer])=>timer.ms===3000);
  assert.equal(fast.length,1);
  state='hidden';
  await act(async()=>{await fast[0][1].fn();});
  assert.equal(checks,2);
  assert.equal([...timers.values()].filter(timer=>timer.ms===3000).length,0);
  assert.match(h.find('.ia-alert-toggle').textContent,/待签收/);
  state='visible';await bellFocus();
  assert.equal(checks,3);
  assert.equal([...timers.values()].filter(timer=>timer.ms===3000).length,1);
});

test('a hung alert read times out, retries independently and ignores a late reply without replacing the draft',async t=>{
  const schedule=window.setTimeout,clear=window.clearTimeout;
  const pending=new Map();
  let next=-1;
  window.setTimeout=(fn,ms,...args)=>{
    if(ms!==8000&&ms!==3000)return schedule(fn,ms,...args);
    const key=next--;
    pending.set(key,{ms,fn});
    return key;
  };
  window.clearTimeout=k=>{if(!pending.delete(k))clear(k);};
  t.after(()=>{window.setTimeout=schedule;window.clearTimeout=clear;});
  const advance=async ms=>{
    const [key,timer]=[...pending].find(([,v])=>v.ms===ms);
    pending.delete(key);await act(async()=>{timer.fn();});
  };
  let stall=false,late,controller;
  const h=await mount(t,(url,method,body,signal)=>{
    if(url.startsWith(base+'/tasks?'))return {items:[]};
    if(url===alertsPath){
      if(!stall)return emptyAlerts;
      if(late)return noticeList(dispatchNotice);
      controller=signal;
      return new Promise(resolve=>{late=resolve;});
    }
  },{application:emergencyApp,direct:false});
  await h.click('发起任务');
  await h.change('.ia-new textarea','林缘有异常');
  stall=true;await bellFocus();
  assert.equal(controller.aborted,false);
  await advance(8000);
  assert.equal(controller.aborted,true);
  await h.click('告警连接中断');
  assert.match(h.find('.ia-inbox').textContent,/正在重试/);
  await h.click(h.find('[aria-label="收起紧急告警"]'));
  await advance(3000);
  assert.match(h.find('.ia-arrival').textContent,/一号林班/);
  await act(async()=>late(emptyAlerts));
  assert.match(h.find('.ia-alert-toggle').textContent,/待签收 1/);
  assert.equal(h.find('.ia-new textarea').value,'林缘有异常');
  assert.equal(pending.size,0);
});

function soundDevice(t){
  const before=window.AudioContext;
  t.after(()=>{window.AudioContext=before;});
  const instances=[],notes=[];
  window.AudioContext=class{
    state='suspended';currentTime=0;destination={};
    constructor(){instances.push(this);}
    async resume(){this.state='running';}
    async close(){this.state='closed';}
    createOscillator(){
      const sequence=[];
      return {frequency:{setValueAtTime:pitch=>sequence.push(pitch)},connect(){},disconnect(){},
        start(){notes.push(sequence);},stop(){this.onended();}};
    }
    createGain(){
      return {connect(){},disconnect(){},gain:{setValueAtTime(){},linearRampToValueAtTime(){},
        exponentialRampToValueAtTime(){}}};
    }
  };
  return {instances,notes};
}

test('only opt-in rings, one cue per new arrival or escalation, and no replay on page changes or exit',async t=>{
  const {instances,notes}=soundDevice(t);
  const existing=Array.from({length:20},(_,i)=>({...dispatchNotice,id:'older-'+i}));
  let latest=existing[19],extra=[];
  const h=await mount(t,url=>{
    if(url.startsWith(base+'/tasks?'))return {items:[]};
    if(url.startsWith(alertsPath)){
      const tail=url.endsWith('offset=20');
      return {items:tail?extra:existing,total:existing.length+extra.length,
        offset:tail?20:0,recent:latest,more:!tail&&!!extra.length};
    }
  },{application:emergencyApp,direct:false});
  assert.equal(instances.length,0);
  await h.click('开启并试响');
  assert.equal(notes.length,1);
  await bellFocus();
  assert.equal(notes.length,1);
  latest={...dispatchNotice,alert:{...dispatchNotice.alert,started_at:'2026-01-01T00:01:00Z'}};
  extra=[latest];
  await bellFocus();await bellFocus();
  assert.equal(notes.length,2);
  await h.click('下一页');await h.click('上一页');
  assert.equal(notes.length,2);
  latest={...latest,alert:{...latest.alert,escalated:true,escalated_at:'2026-01-01T00:03:00Z'}};
  extra=[latest];
  await bellFocus();await bellFocus();
  assert.equal(notes.length,3);
  assert.notDeepEqual(notes[1],notes[2]);
  extra=[];latest=existing[19];
  await bellFocus();
  assert.equal(notes.length,3);
  await h.click('试响');
  await h.click('关闭提示音');
  assert.equal(instances[0].state,'closed');
  latest={...dispatchNotice,id:'quiet',alert:{...due,started_at:'2026-01-01T00:04:00Z'}};
  extra=[latest];await bellFocus();
  assert.equal(notes.length,4);
  await h.click('开启并试响');
  await h.remount();
  assert.equal(instances[1].state,'closed');
  assert.ok(h.button('开启并试响'));
  assert.equal(notes.length,5);
});

test('a denied or interrupted audio context never suppresses alerts or claims it is enabled',async t=>{
  const {instances,notes}=soundDevice(t);
  const Device=window.AudioContext;
  window.AudioContext=class extends Device{async resume(){throw Error('blocked');}};
  let data=emptyAlerts;
  const h=await mount(t,url=>url===alertsPath?data:url.startsWith(base+'/tasks?')?{items:[]}:undefined,
    {application:emergencyApp,direct:false});
  await h.click('告警提醒');
  await h.click('开启并试响');
  assert.equal(instances[0].state,'closed');
  assert.equal(notes.length,0);
  data=noticeList(dispatchNotice);await bellFocus();
  assert.match(h.find('.ia-alert-toggle').textContent,/待签收 1.*提示音不可用/);
  window.AudioContext=Device;
  await h.click('重新试响并开启');
  assert.equal(notes.length,1);
  await act(async()=>{instances[1].state='interrupted';instances[1].onstatechange();});
  assert.equal(instances[1].state,'closed');
  await h.click('重新试响并开启');
  instances[2].state='suspended';
  await bellFocus();
  assert.equal(instances[2].state,'closed');
  assert.equal(h.find('[aria-label="提示音已开启"]'),null);
  await h.click('重新试响并开启');
  await act(async()=>window.dispatchEvent(new window.Event('pagehide')));
  assert.equal(instances[3].state,'closed');
  assert.ok(h.button('开启并试响'));
});

test('the full-screen map displays arrivals without forcing a context switch',async t=>{
  const modal=window.HTMLDialogElement.prototype,show=modal.showModal,close=modal.close;
  modal.showModal=function(){this.open=true;};modal.close=function(){this.open=false;};
  t.after(()=>{modal.showModal=show;modal.close=close;});
  let data=emptyAlerts;
  const h=await mount(t,url=>{
    if(url===alertsPath)return data;
    if(url.startsWith(base+'/tasks?'))return {items:[]};
    if(url.startsWith(base+'/situation?'))return {items:[],maps:[]};
  },{application:emergencyApp,direct:false});
  await h.click('态势地图');await h.click('全屏');
  data=noticeList(dispatchNotice);await bellFocus();
  assert.match(h.find('.fx-large .ia-scene-alert').textContent,/一号林班/);
  await h.click('收起提醒');await bellFocus();
  assert.equal(h.find('.ia-scene-alert'),null);
  data=noticeList({...dispatchNotice,alert:{...dispatchNotice.alert,escalated:true}});
  await bellFocus();
  assert.match(h.find('.fx-large .ia-scene-alert').textContent,/告警升级/);
  await h.click('关闭');
  assert.match(h.find('.ia-alert-toggle').textContent,/已升级/);
});

test('pin the newly arrived notice once and open its alarm image ahead of other cameras',async t=>{
  const older={...fire,id:crypto.randomUUID(),title:'已升级的旧告警'};
  const alarm=crypto.randomUUID(),other=crypto.randomUUID(),second=crypto.randomUUID();
  const materials={...evidence,total:3,items:[
    {...observation,frame:other,coverage:'inside',triggered:false,verdict:'clear'},
    {...observation,frame:second,coverage:'inside'},
    {...observation,frame:alarm,origin:true}]};
  const h=await mount(t,url=>{
    if(url===alertsPath)return {items:[older,fire],recent:fire,total:2};
    if(url.startsWith(base+'/tasks?'))return {items:[older,fire],more:false};
    if(url===path)return {...fire,incident_evidence:materials};
  },{application:emergencyApp,direct:false});
  assert.equal(h.container.querySelectorAll('.ia-alert-item').length,2);
  assert.match(h.find('.ia-alert-item').textContent,/一号林班/);
  await h.click(h.find('.ia-alert-item'));
  assert.match(h.find('.ia-camera-frame').textContent,/首次报警画面/);
  assert.equal(h.photos[0],path+'/frames/'+alarm);
  await h.click(h.find('[aria-label="下一张观测画面"]'));
  assert.equal(h.photos.at(-1),path+'/frames/'+second);
  await h.click(h.find('[aria-label="下一张观测画面"]'));
  assert.equal(h.photos.at(-1),path+'/frames/'+other);
});

test('late evidence is viewable without becoming a live reading',async t=>{
  const frame=crypto.randomUUID();
  const historical={...evidence,items:[],total:0,conflict:false,late_frames:[{frame,delayed:true,observed_at:at}]};
  const h=await mount(t,url=>{
    if(url===alertsPath)return {items:[fire],total:1};
    if(url.startsWith(base+'/tasks?'))return {items:[fire],more:false};
    if(url===path)return {...fire,incident_evidence:historical};
  },{application:emergencyApp,direct:false});
  await h.click(h.find('.ia-alert-item'));
  assert.match(h.find('.ia-camera-frame').textContent,/历史画面/);
  assert.equal(h.photos[0],path+'/frames/'+frame);
  assert.doesNotMatch(h.find('.ia-case').textContent,/烟雾分值 0.93/);
});

test('a busy officer sees sibling alarms and can defer just one while keeping the draft',async t=>{
  let data=emptyAlerts;
  const h=await mount(t,url=>{
    if(url===alertsPath)return data;
    if(url.startsWith(base+'/tasks?'))return {items:[]};
  },{application:emergencyApp,direct:false});
  await h.click('发起任务');
  await h.change('.ia-new textarea','核实中，护林员已到达北坡');
  const older={...dispatchNotice,id:'earlier',title:'林区北门',display_token:'earlier'};
  const second={...dispatchNotice,id:'second',title:'水库东侧',display_token:'sibling'};
  const newest={...dispatchNotice,id:'third',title:'林区西侧',display_token:'latest'};
  data={items:[second,newest],total:3,also_pending:older,recent:newest};
  await bellFocus();
  const group=()=>h.find('.ia-arrival');
  const titles=()=>[...group().querySelectorAll('p')].map(n=>n.textContent);
  for(const item of [older,second,newest]){
    assert.equal(titles().filter(s=>s.includes(item.title)).length,1,item.title);
  }
  const item=[...group().querySelectorAll('p')].find(p=>p.textContent.includes(older.title));
  await h.click(item.parentElement.querySelector('button'));
  await bellFocus();
  assert.ok(!group().textContent.includes(older.title));
  assert.equal(titles().length,2);
  const promoted={...older,alert:{...older.alert,escalated:true,escalated_at:'2026-04-02T12:00:10Z'}};
  data={items:[second,promoted,newest],total:3,recent:promoted};
  await bellFocus();
  assert.match(group().textContent,/告警升级/);
  assert.match(titles()[0],/林区北门/);
  data=noticeList(newest);await bellFocus();
  assert.equal(titles().length,1);
  assert.match(titles()[0],/林区西侧/);
  const late={...second,alert:{...second.alert,started_at:'2020-02-01T12:30:00Z'}};
  data={items:[newest,late],total:2,recent:newest,also_pending:late};
  await bellFocus();
  assert.match(group().textContent,/水库东侧/);
  data=emptyAlerts;await bellFocus();
  assert.equal(group(),null);
  assert.equal(h.find('.ia-new textarea').value,'核实中，护林员已到达北坡');
  assert.ok(h.calls.every(c=>c.method==='GET'));
});

test('several camera notices remain accessible together in the map without leaving it',async t=>{
  const modal=window.HTMLDialogElement.prototype,show=modal.showModal,close=modal.close;
  modal.showModal=function(){this.open=true;};modal.close=function(){this.open=false;};
  t.after(()=>{modal.showModal=show;modal.close=close;});
  let data=emptyAlerts;
  const h=await mount(t,url=>{
    if(url===alertsPath)return data;
    if(url.startsWith(base+'/tasks?'))return {items:[]};
    if(url.startsWith(base+'/situation?'))return {items:[],maps:[]};
  },{application:emergencyApp,direct:false});
  await h.click('态势地图');await h.click('全屏');
  const older={...dispatchNotice,id:'map-sibling',title:'东坡有烟',display_token:'earlier'};
  data={items:[older,dispatchNotice],total:2,recent:dispatchNotice,also_pending:older};
  await bellFocus();
  const banner=()=>h.find('.fx-large .ia-scene-alert');
  assert.match(banner().textContent,/东坡有烟/);
  assert.match(banner().textContent,/一号林班/);
  await h.click(banner().querySelector('button'));await bellFocus();
  assert.match(banner().textContent,/东坡有烟/);
  assert.doesNotMatch(banner().textContent,/一号林班/);
  await h.click(banner().querySelector('button'));await bellFocus();
  assert.equal(banner(),null);
  assert.ok(h.find('.fx-large'));
  await h.click('关闭');
});
