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

async function mount(t,request,{actor='first',direct=true,file,application=app}={}){
  history.replaceState(null,'',direct?'?task='+id:'?view=industry');
  const container=document.createElement('div');document.body.append(container);
  const root=createRoot(container),calls=[],photos=[],unexpected=[],back=[];
  let guard;
  const props={appId:app.id,account:{user_id:actor,workspace_id:'scope',role:'operator'},
    onRegisterGuard:fn=>{guard=fn;},onApps(){},async onBack(){back.push(await guard());},
    async requestJSON(url,init={}){
      const method=init.method||'GET';
      calls.push({url,method,body:init.body});
      if(url===base&&method==='GET')return application;
      const reply=await request(url,method,init.body);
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

test('uncertain flight receipt reuses the original request and cannot skip recovery',async t=>{
  let row={...accepted,current_step_id:'visit',coordination:{stage:'dispatch',flight:null}};
  const messages=[];
  const h=await mount(t,(url,method,data)=>{
    if(url===path&&method==='GET')return row;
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
  await h.click('核对并重试原请求');
  assert.equal(messages.length,2);
  assert.equal(messages[0],messages[1]);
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
