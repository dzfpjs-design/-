import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import React,{act} from 'react';
import {build} from 'vite';
import {JSDOM} from 'jsdom';

let dir,dom,createRoot,Planner;
before(async()=>{
  const project=fileURLToPath(new URL('..',import.meta.url));
  dir=await mkdtemp(join(project,'.test-risk-'));
  dom=new JSDOM('<main></main>');
  const {window}=dom;
  Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  ({createRoot}=await import('react-dom/client'));
  const entry=join(dir,'entry.js'),bundle=join(dir,'camera.mjs');
  await writeFile(entry,"export {default as Planner} from '../src/IndustryRisk.jsx';");
  const {output}=await build({root:project,configFile:false,logLevel:'error',build:{ssr:entry,write:false,minify:false}});
  await writeFile(bundle,output.find(part=>part.isEntry).code);
  ({Planner}=await import(pathToFileURL(bundle)));
});
after(async()=>{dom?.window.close();if(dir)await rm(dir,{force:true,recursive:true});});

async function mount(t,component,props){
  const root=createRoot(document.querySelector('main'));
  t.after(async()=>{await act(async()=>root.unmount());});
  await act(async()=>root.render(React.createElement(component,props)));
}
const find=selector=>document.querySelector(selector);
const button=name=>[...document.querySelectorAll('button')].find(node=>node.textContent===name);
const click=target=>act(async()=>(typeof target==='string'?button(target):target).click());
async function fill(key,value){
  const el=[...document.querySelectorAll('label')].find(label=>label.textContent===key).querySelector('input');
  await act(async()=>{
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,value);
    el.dispatchEvent(new window.Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
  });
}
test('planner saves edits, recovers, confirms once and opens patrol from history',async t=>{
  const state={release_id:'new',can_edit:true,recipient:'user',role:'巡护负责人',history:[],subjects:['北坡']};
  let seen,created=0;
  async function requestJSON(url,opts){
    if(!opts.body)return structuredClone(state);
    const body=JSON.parse(opts.body);
    if(url.endsWith('/confirm')){
      assert.equal(body.accept,true);
      assert.equal(body.previous,'saved');
      created++;state.history=[{task_id:'patrol',...state.current.results[0]}];
    }else{
      assert.equal(body.plan.zones[0].name,'北坡');
      assert.equal(body.plan.source,'预报站');
      const route={start:'2027-08-07T10:00',end:'2027-08-07T11:00',minutes:20,stops:['北坡'],path:['站','北坡','站'],places:[]};
      state.current={plan:body.plan,id:'saved',results:body.prepare?[route]:[]};
    }
    return {};
  }
  await mount(t,Planner,{app:{release_id:'new'},path:'/industry-apps/a',requestJSON,open:id=>seen=id});
  await fill('预报来源','预报站');
  await click('保存草稿');
  assert.match(find('dialog').textContent,/草稿已保存/);
  await click('核对道路');
  await click('生成巡护建议');
  await click('安排巡护');
  await click('取消');
  assert.equal(created,0);
  await click('安排巡护');
  await click('确认派发巡护');
  await click('查看任务');
  assert.equal(created,1);assert.equal(seen,'patrol');
});
