import test, {before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {join} from 'node:path';
import React,{act} from 'react';
import {JSDOM} from 'jsdom';
import {build} from 'vite';
import {flowSignature} from '../src/setup-schema.js';

const project=fileURLToPath(new URL('..',import.meta.url));
let dir, Launcher, dom, createRoot;
before(async()=>{
  dir=await mkdtemp(join(project,'.test-industry-'));
  dom=new JSDOM('<main></main>',{url:'https://studio.example/'});
  Object.assign(globalThis,{window:dom.window,document:dom.window.document,IS_REACT_ACT_ENVIRONMENT:true});
  ({createRoot}=await import('react-dom/client'));
  const built=await build({root:project,configFile:false,logLevel:'error',build:{
    ssr:join(project,'src/IndustryLauncher.jsx'),write:false,minify:false,rollupOptions:{output:{inlineDynamicImports:true}}
  }});
  const entry=join(dir,'launcher.mjs');
  await writeFile(entry,built.output.find(part=>part.isEntry).code);
  Launcher=(await import(pathToFileURL(entry))).default;
});
after(async()=>{
  dom?.window.close();
  if(dir)await rm(dir,{recursive:true,force:true});
});

const members=[{id:'one',role:'admin',name:'林主管'},{id:'two',role:'operator',name:'王专员'},{id:'read',role:'viewer',name:'只读'}];
const apps=[{id:'old',name:'已存应用',domain:'资源',business_count:2}];
function draft(){
  const workspace={instanceProfile:{name:'巡查试办',domain:'资源'},flows:{},materials:[]};
  for(const [key,name,agents] of [
    ['inspect','巡查',['人工确认','业务智能体']],
    ['verify','异常核查',['多模感知智能体','数据管理智能体','人工确认']],
    ['changed','修改后待复核',['业务智能体']],
    ['pending','尚未核对',['人工确认']],
  ]){
    const flow={candidateKey:key,candidateBasisHash:'basis-'+key,trigger:'人工发起',output:name+'结论',
      steps:agents.map((agent,i)=>({id:String(i),name:'处理'+i,agent,role:agent==='人工确认'?'值班岗':'',output:'步骤产出'+i}))};
    workspace.flows[name]=flow;
    if(key!=='pending'){
      flow.candidateContentReview={business:name,signature:JSON.stringify({
        business:name,flow:JSON.parse(flowSignature(workspace,flow)),candidateKey:key,candidateBasisHash:flow.candidateBasisHash
      })};
    }
    if(key==='changed')flow.steps[0].output='新产出';
  }
  workspace.businesses=Object.keys(workspace.flows);
  return workspace;
}
async function mount(t,options={}){
  if(!options.resume)window.localStorage.clear();
  const container=document.createElement('div');document.body.append(container);
  const root=createRoot(container), calls=[], entries=[], requests=[];
  t.after(async()=>{await act(async()=>root.unmount());container.remove();});
  const props={
    revision:12,workspace:options.workspace||draft(),initialBusiness:'异常核查',
    account:{user_id:'one',role:options.role||'admin',workspace_id:'scope'},
    onClose(){},async onEnter(id){entries.push(id);return options.onEnter?.(id);},
    async requestJSON(path,init={}){
      calls.push(path);
      if(path==='/instances/members')return options.members ? options.members() : members;
      if(options.versionAPI&&path.startsWith('/industry-apps/'))return options.versionAPI(path,init);
      assert.equal(path,'/industry-apps');
      if(!init.body)return options.apps ? options.apps() : apps;
      assert.equal(init.method,'POST');
      const request=JSON.parse(init.body);
      requests.push(request);
      return options.post ? options.post(request,requests.length) : {id:'new',name:request.name,domain:request.domain};
    }
  };
  const render=async changes=>{Object.assign(props,changes);await act(async()=>root.render(React.createElement(Launcher,props)));};
  await render();
  const get=selector=>container.querySelector(selector);
  const all=selector=>[...container.querySelectorAll(selector)];
  const click=async el=>{assert.ok(el);await act(async()=>el.click());};
  const field=async(el,value)=>{assert.ok(el);await act(async()=>{
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,value);
    el.dispatchEvent(new window.Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
  });};
  return {calls,entries,requests,render,get,all,click,field,container};
}

test('only current reviews are offered, initial business is selected and only its roles are submitted',async t=>{
  const w=draft(),before=structuredClone(w);
  const h=await mount(t,{workspace:w});
  assert.equal(h.all('.industry-choice').length,2);
  assert.match(h.get('.industry-choice').textContent,/异常核查/);
  assert.ok(h.get('.industry-choice input').checked);
  assert.equal(h.all('.industry-binding').length,1);
  assert.equal(h.all('select option').some(opt=>opt.value==='read'),false);
  await h.click(h.get('.industry-choice summary'));
  assert.match(h.get('details[open]').textContent,/多模感知智能体/);
  assert.match(h.get('details[open]').textContent,/步骤产出0/);
  assert.doesNotMatch(h.container.textContent,/观测核对人员|资料核对人员|业务负责人/);
  assert.match(h.get('.industry-auto').textContent,/多模感知智能体 · 1 步/);
  assert.match(h.get('details[open]').textContent,/业务成果.*异常核查结论/);
  assert.equal(h.get('dialog h2').textContent,'业务应用');
  assert.equal(h.get('.industry-bottom button').textContent,'生成业务应用');
  assert.match(h.get('.industry-bottom label').textContent,/已确认岗位分配/);
  assert.doesNotMatch(h.container.textContent,/测试|演练|模拟|代填|试办|联调/);
  await h.click(h.all('.industry-choice input')[1]);
  assert.equal(h.all('.industry-binding').length,1);
  await h.click(h.all('.industry-choice input')[1]);
  await h.click(h.get('.industry-bottom input'));
  assert.equal(h.get('.industry-primary').disabled,false);
  await h.field(h.get('select[aria-label="值班岗"]'),'two');
  assert.ok(h.get('.industry-primary').disabled);
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  assert.equal(h.requests.length,1);
  const {request_id,...body}=h.requests[0];
  assert.match(request_id,/^[0-9a-f-]{36}$/);
  assert.deepEqual(body,{revision:12,name:'巡查试办',domain:'资源',keys:['verify'],confirm_manual:true,execution:'agents',
    bindings:{值班岗:'two'}});
  assert.deepEqual(h.entries,['new']);assert.deepEqual(w,before);
});

test('profile fields are required, POST retries reuse the intent and failed navigation does not regenerate',async t=>{
  const w=draft();
  w.instanceProfile.name='';
  const h=await mount(t,{workspace:w,
    post(req,n){if(n===1)throw Error('暂时无法连接');return {id:'created',name:req.name,domain:req.domain};},
    onEnter(){return false;}});
  const name=h.get('.industry-identify input');
  assert.ok(h.get('.industry-bottom input').disabled);
  await h.field(name,'长'.repeat(81));
  assert.ok(h.get('.industry-bottom input').disabled);
  await h.field(name,'新应用');
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  assert.equal(h.requests.length,1);assert.equal(name.value,'新应用');
  assert.match(h.container.textContent,/暂时无法连接/);
  await h.click(h.get('.industry-primary'));
  assert.deepEqual(h.requests[1],h.requests[0]);
  assert.match(h.get('.industry-app').textContent,/新应用/);
  await h.click(h.get('.industry-primary'));
  assert.equal(h.requests.length,2);
  assert.deepEqual(h.entries,['created','created']);
});

test('operators can enter existing applications without fetching members, managing roles or generating',async t=>{
  const h=await mount(t,{role:'operator'});
  assert.deepEqual(h.calls,['/industry-apps']);assert.equal(h.get('.industry-builder'),null);
  await h.click(h.get('.industry-app'));assert.deepEqual(h.entries,['old']);assert.equal(h.requests.length,0);
});

test('late response after a workspace change cannot open a stale application',async t=>{
  let finish;
  const h=await mount(t,{post:req=>new Promise(resolve=>{finish=()=>resolve({id:'late',name:req.name,domain:req.domain});})});
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  assert.ok(h.get('.industry-primary').disabled);
  await h.render({account:{user_id:'one',workspace_id:'different',role:'admin'}});
  await act(async()=>finish());
  assert.deepEqual(h.entries,[]);assert.equal(h.all('.industry-app').length,1);
});

test('member lookup error is recoverable and never prevents opening saved apps',async t=>{
  let reads=0;
  const h=await mount(t,{members(){if(++reads===1)throw Error('成员暂时无法读取');return members;}});
  await h.click(h.get('.industry-app'));assert.deepEqual(h.entries,['old']);
  assert.ok(h.get('.industry-bottom input').disabled);
  await h.click(h.get('.industry-plan section:last-child button'));
  assert.equal(h.all('.industry-binding').length,1);
  assert.equal(h.get('.industry-bottom input').disabled,false);
});

test('stopping the wait keeps the form and retry key and ignores the late first response',async t=>{
  let late;
  const h=await mount(t,{post(req,n){
    const app={id:'recovered',name:req.name,domain:req.domain};
    return n===1 ? new Promise(resolve=>{late=()=>resolve(app);}) : app;
  }});
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  await h.click(h.get('.industry-bottom .industry-link'));
  assert.match(h.container.textContent,/已停止等待/);
  await h.click(h.get('.industry-primary'));
  assert.deepEqual(h.requests[1],h.requests[0]);
  await act(async()=>late());
  assert.deepEqual(h.entries,['recovered']);
});

test('on a narrow screen select 15 reviewed businesses, assign all then adjust one, and retain changes on resize',async t=>{
  const prior=window.matchMedia;
  let resize;
  const media={matches:true,addEventListener(event,fn){if(event==='change')resize=fn;},
    removeEventListener(event,fn){if(event==='change'&&fn===resize)resize=null;}};
  window.matchMedia=()=>media;
  t.after(()=>{window.matchMedia=prior;});
  const w=draft();
  for(let n=1;n<=13;n++){
    const name='业务'+n, key='business-'+n;
    const flow=structuredClone(w.flows['巡查']);
    delete flow.candidateContentReview;
    flow.candidateKey=key;
    flow.candidateBasisHash='basis-'+key;
    flow.steps[0].role='办理岗'+n;
    w.businesses.push(name);
    w.flows[name]=flow;
    flow.candidateContentReview={business:name,signature:JSON.stringify({
      business:name,flow:JSON.parse(flowSignature(w,flow)),candidateKey:key,candidateBasisHash:flow.candidateBasisHash
    })};
  }
  const h=await mount(t,{workspace:w});
  const [business,staff]=h.all('.industry-plan section');
  const [choose,assign]=h.all('[aria-label="配置内容"] button');
  assert.equal(business.hidden,false);
  assert.equal(staff.hidden,true);
  const selectAll=business.querySelector('button');
  await h.click(selectAll);
  assert.equal(h.all('.industry-choice input:checked').length,15);
  assert.match(choose.textContent,/15/);
  await h.click(selectAll);
  assert.equal(h.all('.industry-choice input:checked').length,0);
  await h.click(selectAll);
  await h.click(assign);
  assert.equal(business.hidden,true);
  assert.equal(staff.hidden,false);
  assert.equal(h.all('.industry-binding select').length,14);
  await h.click(h.get('.industry-bottom input'));
  const bulk=h.get('select[aria-label="统一分配所选业务的岗位"]');
  await h.field(bulk,'two');
  assert.equal(h.get('.industry-bottom input').checked,false);
  assert.ok(h.all('.industry-binding select').every(el=>el.value==='two'));
  await h.field(h.get('select[aria-label="办理岗13"]'),'one');
  await h.click(choose);
  assert.equal(h.all('.industry-choice input:checked').length,15);
  await act(async()=>{media.matches=false;resize();});
  assert.equal(business.hidden,false);
  assert.equal(staff.hidden,false);
  assert.equal(h.get('select[aria-label="办理岗13"]').value,'one');
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-bottom .industry-primary'));
  assert.equal(h.requests[0].keys.length,15);
  assert.equal(h.requests[0].bindings['办理岗13'],'one');
  assert.equal(Object.values(h.requests[0].bindings).filter(v=>v==='two').length,13);
  assert.deepEqual(h.entries,['new']);
});

test('technical logins never appear in individual or shared selectors, but assignments submit original account IDs',async t=>{
  const names=['ga_ui_admin_2026_1201','ga_ui_operator_2026_1202'];
  const h=await mount(t,{members:()=>members.map((m,i)=>({...m,name:names[i]||m.name}))});
  const controls=h.all('.industry-plan select');
  assert.equal(controls.length,1);
  for(const select of controls){
    for(const name of names)assert.equal(select.textContent.includes(name),false);
    const self=select.querySelector('option[value="one"]');
    const operator=select.querySelector('option[value="two"]');
    assert.match(self.textContent,/本人/);
    assert.notEqual(self.textContent,operator.textContent);
    assert.ok(operator.textContent.trim());
  }
  await h.field(h.get('select[aria-label="值班岗"]'),'two');
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-bottom .industry-primary'));
  assert.equal(h.requests[0].bindings['值班岗'],'two');
  assert.deepEqual(Object.keys(h.requests[0].bindings),['值班岗']);
});

test('an entirely automatic workflow needs no human assignee or member lookup',async t=>{
  const workspace=draft(), business='异常核查', flow=workspace.flows[business];
  workspace.businesses=[business];flow.steps.pop();
  flow.candidateContentReview.signature=JSON.stringify({
    business,flow:JSON.parse(flowSignature(workspace,flow)),candidateKey:flow.candidateKey,candidateBasisHash:flow.candidateBasisHash});
  const h=await mount(t,{workspace});
  assert.ok(!h.calls.includes('/instances/members'));
  assert.match(h.container.textContent,/无需分配人工岗位/);
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  assert.deepEqual(h.requests[0].bindings,{});
  assert.equal(h.requests[0].execution,'agents');
});

function published(overrides={}) {
  return {id:'existing',name:'林区管理',domain:'林业',execution:'agents',
    release_id:'second',release_number:2,roles:{值班岗:{user_id:'two'}},
    businesses:[{...draft().flows['巡查'],key:'inspect',name:'巡查'}],business_count:1,...overrides};
}
function historyRows() {
  return [published({pending_count:2,active:true}),published({active:false,pending_count:1,
    release_id:'first',release_number:1,businesses:[{key:'verify',name:'异常核查'}]})];
}

test('update targets only the chosen app, keeps old assignments and retries the same signed choices',async t=>{
  const old=published();
  old.businesses[0].steps[0].output='原步骤的产出';
  old.businesses.push({name:'已停用业务',key:'retired'});
  const h=await mount(t,{apps:()=>[old,published({id:'same-name'})],versionAPI:path=>{
    assert.equal(path,'/industry-apps/existing');
    return old;
  },post:(body,n)=>{
    if(n===1)throw Object.assign(Error('Network error'),{detail:'请先撤销观测授权。'});
    return published({release_id:'third',release_number:3});
  }});
  await h.field(h.get('.industry-identify input'),'待完成的新应用');
  await h.click(h.get('.industry-entry-links button'));
  assert.equal(h.get('.industry-identify input').value,'林区管理');
  assert.equal(h.get('.industry-binding select').value,'two');
  assert.deepEqual(h.all('.industry-choice input').map(el=>el.checked),[false,true]);
  assert.match(h.get('.industry-changes').textContent,/流程调整.*巡查/);
  assert.match(h.get('.industry-changes').textContent,/移除业务.*已停用业务/);
  await h.click(h.get('.industry-choice input'));
  assert.match(h.get('.industry-changes').textContent,/新增业务.*异常核查/);
  await h.click(h.get('.industry-builder .industry-edit-nav button:last-child'));
  assert.equal(h.get('.industry-identify input').value,'待完成的新应用');
  await h.click(h.get('.industry-entry-links button'));
  assert.equal(h.get('.industry-primary').disabled,true);
  await h.click(h.get('.industry-bottom input'));
  await h.click(h.get('.industry-primary'));
  assert.match(h.get('[role=alert]').textContent,/请先撤销观测授权/);
  assert.equal(h.entries.length,0);
  const {request_id,...body}=h.requests[0];
  assert.deepEqual(body,{target_id:'existing',base_release_id:'second',keys:['inspect','verify'],
    revision:12,name:'林区管理',domain:'林业',bindings:{值班岗:'two'},execution:'agents',confirm_manual:true});
  assert.match(request_id,/^[0-9a-f-]{36}$/);
  await h.click(h.get('.industry-primary'));
  assert.deepEqual(h.requests[0],h.requests[1]);
  assert.deepEqual(h.entries,['existing']);
});

test('restore requires a historical choice, shows impact, and retries with the same request after uncertainty',async t=>{
  const old=published(),posts=[];
  const h=await mount(t,{apps:()=>[old],versionAPI:(path,init)=>{
    if(path==='/industry-apps/existing/versions')return historyRows();
    assert.equal(path,'/industry-apps/existing/restore');
    assert.equal(init.method,'POST');
    posts.push(JSON.parse(init.body));
    if(posts.length===1)throw Error('暂时无法连接');
    return published({release_id:'third',release_number:3});
  }});
  await h.click(h.get('.industry-entry-links button:last-child'));
  assert.match(h.get('.industry-versions').textContent,/第 2 版 · 当前使用/);
  assert.match(h.get('.industry-versions').textContent,/2 项在办/);
  assert.equal(h.get('.industry-version-list .is-current button'),null);
  await h.click(h.get('.industry-version-list button'));
  assert.equal(posts.length,0);
  assert.match(h.get('.industry-restore').textContent,/已有任务.*授权不会恢复/);
  assert.match(h.get('.industry-restore').textContent,/移除业务.*巡查/);
  await h.click(h.get('.industry-restore button'));
  assert.equal(h.get('.industry-restore'),null);
  assert.equal(posts.length,0);
  await h.click(h.get('.industry-version-list button'));
  await h.click(h.get('.industry-restore .industry-primary'));
  assert.match(h.get('[role=alert]').textContent,/暂时无法连接/);
  await h.click(h.get('.industry-restore .industry-primary'));
  assert.deepEqual(posts[0],posts[1]);
  assert.equal(posts[0].base_release_id,'second');
  assert.equal(posts[0].source_release_id,'first');
  assert.match(posts[0].request_id,/^[0-9a-f-]{36}$/);
  assert.deepEqual(h.entries,['existing']);
  assert.equal(h.get('.industry-versions'),null);
});

test('released business remains inaccessible for version changes to operators',async t=>{
  const h=await mount(t,{apps:()=>[published()],role:'operator'});
  assert.equal(h.get('.industry-entry-links'),null);
  await h.click(h.get('.industry-app'));
  assert.deepEqual(h.entries,['existing']);
  assert.deepEqual(h.calls,['/industry-apps']);
});

test('stale version prevents publish and a removed account is never replaced with self',async t=>{
  let old=published();
  const h=await mount(t,{apps:()=>[old],versionAPI:()=>old});
  await h.click(h.get('.industry-entry-links button'));
  await h.click(h.get('.industry-bottom input'));
  old=published({release_id:'third',release_number:3,roles:{值班岗:{user_id:'departed'}}});
  await h.click(h.get('.industry-apps .industry-title button'));
  assert.equal(h.get('.industry-primary').disabled,true);
  await h.click(h.get('.industry-builder [role=alert] button'));
  assert.match(h.get('.industry-builder h3').textContent,/第 3 版/);
  assert.equal(h.get('.industry-binding select').value,'');
  assert.equal(h.get('.industry-primary').disabled,true);
  assert.equal(h.requests.length,0);
});

test('step photo and independent review policies are visible and compared with the published rules',async t=>{
  const old=published();
  const workspace=draft(),flow=workspace.flows['巡查'];
  flow.steps[0].photoRequired=true;
  flow.steps[0].independentReview=true;
  flow.candidateContentReview.signature=JSON.stringify({
    business:'巡查',flow:JSON.parse(flowSignature(workspace,flow)),candidateKey:'inspect',candidateBasisHash:flow.candidateBasisHash
  });
  const h=await mount(t,{workspace,apps:()=>[old],versionAPI:()=>old});
  await h.click(h.get('.industry-entry-links button'));
  await h.click(h.all('.industry-choice summary')[1]);
  assert.match(h.get('.industry-choice details[open]').textContent,/须上传照片 · 独立审核/);
  assert.match(h.get('.industry-changes').textContent,/巡查 · 处理0.*无额外要求 → 须上传照片、独立审核/);
  old.businesses[0].steps[0].photo_required=true;
  old.businesses[0].steps[0].independent_review=true;
  await h.click(h.get('.industry-entry-links button'));
  assert.doesNotMatch(h.get('.industry-changes').textContent,/流程调整/);
});

test('lost response survives reopening, lookup is read-only and retry retains the original request',async t=>{
  const first=await mount(t,{post(){throw Error('通信中断');}});
  await first.click(first.get('.industry-bottom input'));
  await first.click(first.get('.industry-primary'));
  const sent=first.requests[0];
  assert.equal(window.localStorage.length,1);
  assert.doesNotMatch(JSON.stringify(window.localStorage),/异常核查|巡查试办|值班岗/);
  const lookups=[];
  const second=await mount(t,{resume:true,versionAPI(path,init){
    lookups.push(path);
    assert.equal(init.body,undefined);
    return {saved:false};
  }});
  assert.deepEqual(lookups,['/industry-apps/receipts/'+sent.request_id]);
  assert.match(second.get('.industry-receipt').textContent,/按原选择重试/);
  assert.equal(second.requests.length,0);
  await second.click(second.get('.industry-bottom input'));
  await second.click(second.get('.industry-primary'));
  assert.deepEqual(second.requests,[sent]);
  assert.equal(window.localStorage.length,0);
});

test('recover a confirmed publication without republishing or silently entering an old version',async t=>{
  const first=await mount(t,{post(){throw Error('超时');}});
  await first.click(first.get('.industry-bottom input'));
  await first.click(first.get('.industry-primary'));
  const recovered=await mount(t,{resume:true,versionAPI:()=>({saved:true,id:'confirmed',name:'巡查',release_number:3,current:false})});
  assert.match(recovered.get('.industry-receipt').textContent,/第 3 版已保存，已有更新版本/);
  await recovered.click(recovered.get('.industry-receipt button'));
  assert.deepEqual(recovered.entries,['confirmed']);
  assert.equal(recovered.requests.length,0);
  await recovered.click(recovered.all('.industry-receipt button')[1]);
  assert.equal(recovered.get('.industry-receipt'),null);
  assert.equal(window.localStorage.length,0);
});

test('rollback shows changed requirements beside confirmation even when both workflows have the same name',async t=>{
  const rows=historyRows();
  rows[1].businesses=rows[0].businesses;
  rows[1].changes=['巡查 · 现场核查　要求　无额外要求 → 须上传照片','巡查 · 复核归档　要求　独立审核 → 无额外要求'];
  rows[1].context={observations:1,references:2,model:false,automation:false,prior_days:365};
  const h=await mount(t,{apps:()=>[published()],versionAPI:()=>rows});
  await h.click(h.get('.industry-entry-links button:last-child'));
  assert.match(h.get('.industry-versions').textContent,/1 项观测、2 份参考资料/);
  await h.click(h.get('.industry-version-list button'));
  for(const change of rows[1].changes)assert.ok(h.get('.industry-restore').textContent.includes(change));
  assert.equal(h.requests.length,0);
});
