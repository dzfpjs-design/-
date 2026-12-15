import test from 'node:test';
import assert from 'node:assert/strict';
import React,{act} from 'react';
import {JSDOM} from 'jsdom';
import {createServer} from 'vite';

test('a material refresh keeps the open trial, its unsaved input and selection',async()=>{
 const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost/'});
 const globals={window:dom.window,document:dom.window.document,sessionStorage:dom.window.sessionStorage,
   navigator:dom.window.navigator,IS_REACT_ACT_ENVIRONMENT:true};
 const old=new Map(Object.keys(globals).map(name=>[name,Object.getOwnPropertyDescriptor(globalThis,name)]));
 for(const [name,value] of Object.entries(globals))Object.defineProperty(globalThis,name,{value,configurable:true});
 dom.window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
 dom.window.HTMLDialogElement.prototype.close=function(){this.open=false;};
 const server=await createServer({configFile:false,server:{middlewareMode:true,hmr:false,ws:false},optimizeDeps:{noDiscovery:true}});
 let root;
 try{
  const {createRoot}=await import('react-dom/client');
  const {default:Review,draftContentSignature}=await server.ssrLoadModule('/src/DraftContentReview.jsx');
  const material={id:'m1',version:1,hash:'a'.repeat(64),engine:'native-docx-v1'};
  const flow={candidateKey:'example',trigger:'接报',output:'记录',steps:[{id:'a',name:'核对',agent:'人工确认',sourceId:'m1',role:'值班员',output:'意见'}]};
  const workspace={materials:[material],instanceProfile:{},businesses:['核验'],flows:{核验:flow},businessCandidates:{origin:'local_summary',material}};
  flow.candidateContentReview={business:'核验',signature:draftContentSignature(workspace,flow,'核验'),confirmedAt:'2026-12-14'};
  let reads=0;
  const request=async path=>{
    assert.equal(path,'/setup/candidates/example/trial?revision=2');reads++;
    return {revision:2,trial:{id:'r',business:'核验',version:2,candidate_key:'example',current_step_id:'a',note:'',history:[],status:'active'}};
  };
  root=createRoot(document.getElementById('root'));
  const Btn=({primary,...props})=>React.createElement('button',props);
  const render=async status=>act(async()=>root.render(React.createElement(Review,{account:{user_id:'u',workspace_id:'w',role:'admin'},
     business:'核验',workspace,flow,Btn,canonicalMaterials:[material],materialStatusRead:status,canManage:true,request,prepareDraft:async()=>2})));
  await render('ready');
  await act(async()=>[...document.querySelectorAll('button')].find(b=>b.textContent==='预览流程').click());
  const area=document.querySelector('dialog textarea');
  assert.ok(area);
  await act(async()=>{
    Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype,'value').set.call(area,'待现场核实');
    area.dispatchEvent(new dom.window.Event('input',{bubbles:true}));
  });
  await render('loading');await render('ready');
  assert.equal(document.querySelector('dialog textarea'),area);
  assert.equal(area.value,'待现场核实');assert.equal(reads,1);
  await render('failed');
  assert.equal(area.disabled,true);assert.equal(area.value,'待现场核实');
 }finally{
  if(root)await act(async()=>root.unmount());await server.close();dom.window.close();
  for(const [key,value] of old)if(value)Object.defineProperty(globalThis,key,value);else delete globalThis[key];
 }
});
