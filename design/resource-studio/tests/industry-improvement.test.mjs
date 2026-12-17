// Component interaction contract. PostgreSQL cases are exercised by test_industry_improvement.py.
import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {join} from 'node:path';
import React,{act} from 'react';
import {JSDOM} from 'jsdom';
import {build} from 'vite';

const project=fileURLToPath(new URL('..',import.meta.url));
let dir,Panel,dom,createRoot;
before(async()=>{
  dir=await mkdtemp(join(project,'.test-improve-'));
  dom=new JSDOM('<main></main>',{url:'https://desk.invalid/setup/'});
  const {window}=dom;
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
  ({createRoot}=await import('react-dom/client'));
  const built=await build({root:project,configFile:false,logLevel:'error',build:{
    ssr:join(project,'src/IndustryImprovement.jsx'),write:false,minify:false,rollupOptions:{output:{inlineDynamicImports:true}}
  }});
  const entry=join(dir,'panel.mjs');
  await writeFile(entry,built.output.find(part=>part.isEntry).code);
  Panel=(await import(pathToFileURL(entry))).default;
});
after(async()=>{dom?.window.close();if(dir)await rm(dir,{recursive:true,force:true});});

const path='/industry-apps/app',a=crypto.randomUUID(),b=crypto.randomUUID(),id=crypto.randomUUID();
const cases=[a,b].map((id,i)=>({id,title:'烟雾核查',business:'火情监测',subject:['西坡','东山'][i],
  evidence:'现场已核查，系雾气。',at:'2026-11-01T01:23:00Z',token:String(i).repeat(64),agents:['business','perception']}));
const pending={id,version:1,task_id:a,state:'pending',business:'火情监测',subject:'西坡',trial_subject:'西坡',
  reason:'雾气容易误判',agent:'perception',advice:'核对可见光画面',checks:[],decisions:[],actions:['evaluate'],eligible:[b]};

async function panel(t,get,save){
  const container=document.createElement('div'),root=createRoot(container);
  document.body.append(container);
  t.after(async()=>{await act(async()=>root.unmount());container.remove();});
  const post=[],opened=[];
  const props={path,onClose:()=>opened.push('closed'),open:id=>opened.push(id),requestJSON:async(url,init)=>{
    assert.equal(url,path+'/improvements');
    if(init.method!=='POST')return get();
    const row=JSON.parse(init.body);post.push(row);
    return save(row,post.length);
  }};
  await act(async()=>root.render(React.createElement(Panel,props)));
  const find=selector=>container.querySelector(selector);
  const button=name=>[...container.querySelectorAll('button')].find(el=>el.textContent===name);
  async function click(name){
    const el=button(name);assert.ok(el&&!el.matches(':disabled'),name);
    await act(async()=>el.click());
  }
  async function fill(name,value){
    const el=find('[aria-label="'+name+'"]');assert.ok(el&&!el.matches(':disabled'),name);
    await act(async()=>{
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,value);
      el.dispatchEvent(new window.Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
    });
  }
  return {container,post,button,find,click,fill,opened};
}

test('propose from archived evidence, retry exact original and open source after success',async t=>{
  const h=await panel(t,()=>({release:2,cases,items:[]}),(row,count)=>{
    if(count===1)throw Error('offline');
    return {release:2,cases,items:[{...pending,actions:[]}]};
  });
  await h.click('提出建议');await h.fill('归档任务',a);
  assert.match(h.container.textContent,/现场已核查，系雾气/);
  await h.fill('改进对象','perception');await h.fill('核对提醒',pending.advice);await h.fill('提出依据',pending.reason);
  await h.click('提交建议');
  assert.ok(h.find('[aria-label="核对提醒"]').matches(':disabled'));
  await h.click('重试保存');
  assert.deepEqual(h.post[0],h.post[1]);
  assert.deepEqual(h.post[0],{action:'propose',request_id:h.post[0].request_id,release:2,reason:pending.reason,
    task_id:a,case_token:cases[0].token,trial_subject:'西坡',agent:'perception',advice:pending.advice});
  assert.ok(!h.button('批准试用'));
  assert.ok(!h.container.textContent.includes(a));
  await h.click('查看原单');assert.deepEqual(h.opened,['closed',a]);
});

test('only assigned comparison and review actions appear, with explicit manual outcome and audit notes',async t=>{
  const h=await panel(t,()=>({release:3,cases,items:[pending]}),(row,count)=>({
    release:3,cases,items:[count===1?{...pending,version:2,actions:['approve','reject'],eligible:[],
      checks:[{...row,phase:'holdout',result:'better',title:cases[1].title}]}:
      {...pending,version:3,state:'active',actions:['pause','rollback']}]
  }));
  await h.click('对照复核');
  assert.equal(h.find('[aria-label="对照任务"]').options.length,2);
  await h.fill('对照任务',b);
  for(const key of ['原方式','改进后']){
    await h.fill(key+'核实结果',key==='原方式'?'false_alarm':'normal');
    await h.fill(key+'复核分钟',3.5);await h.fill(key+'响应秒数',20);await h.fill(key+'单件成本（元）',0);
  }
  await h.fill('对照依据','已查两路画面');await h.click('保存对照');
  assert.deepEqual(h.post[0].baseline,{miss:false,false_alarm:true,minutes:3.5,seconds:20,cost:0});
  assert.equal(h.post[0].candidate.false_alarm,false);
  assert.equal(h.post[0].case_token,cases[1].token);
  await h.click('批准试用');
  assert.match(h.find('details[open]').textContent,/已查两路画面/);
  await h.fill('处理意见','限西坡核对');await h.click('确认批准');
  assert.deepEqual(h.post[1],{action:'approve',request_id:h.post[1].request_id,release:3,
    version:2,id,reason:'限西坡核对'});
  assert.ok(h.button('暂停试用')&&h.button('回退'));
});

test('empty and failed reads recover without offering a proposal on unavailable cases',async t=>{
  let n=0;
  const h=await panel(t,()=>{if(!n++)throw Error();return {release:1,cases:[],items:[]};});
  assert.ok(!h.button('提出建议'));
  await h.click('重试');assert.ok(h.button('提出建议').disabled);
  assert.match(h.container.textContent,/暂无经人工复核/);
});
