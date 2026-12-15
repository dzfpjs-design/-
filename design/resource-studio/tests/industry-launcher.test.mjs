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
  dom=new JSDOM('<main></main>');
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
      assert.equal(path,'/industry-apps');
      if(!init.body)return apps;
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
  assert.equal(h.all('.industry-binding').length,3);
  assert.equal(h.all('select option').some(opt=>opt.value==='read'),false);
  await h.click(h.get('.industry-choice summary'));
  assert.match(h.get('details[open]').textContent,/多模感知智能体 · 观测核对人员代填/);
  assert.match(h.get('details[open]').textContent,/步骤产出0/);
  await h.click(h.all('.industry-choice input')[1]);
  assert.equal(h.all('.industry-binding').length,4);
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
  assert.deepEqual(body,{revision:12,name:'巡查试办',domain:'资源',keys:['verify'],confirm_manual:true,
    bindings:{观测核对人员:'one',资料核对人员:'one',值班岗:'two'}});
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
  assert.equal(h.all('.industry-binding').length,3);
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
