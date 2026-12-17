import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import React,{act} from 'react';
import {build} from 'vite';
import {JSDOM} from 'jsdom';

let dir,dom,createRoot,Management,Coordination;
before(async()=>{
  const project=fileURLToPath(new URL('..',import.meta.url));
  dir=await mkdtemp(join(project,'.test-camera-'));
  dom=new JSDOM('<main></main>');
  const {window}=dom;
  Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  ({createRoot}=await import('react-dom/client'));
  const entry=join(dir,'entry.js'),bundle=join(dir,'camera.mjs');
  await writeFile(entry,"export {default as Management} from '../src/IndustryMonitoring.jsx';export {Coordination} from '../src/IndustryCoordination.jsx';");
  const {output}=await build({root:project,configFile:false,logLevel:'error',build:{ssr:entry,write:false,minify:false}});
  await writeFile(bundle,output.find(part=>part.isEntry).code);
  ({Management,Coordination}=await import(pathToFileURL(bundle)));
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
  const el=find('[aria-label="'+key+'"]');
  await act(async()=>{
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value').set.call(el,value);
    el.dispatchEvent(new window.Event(el.tagName==='SELECT'?'change':'input',{bubbles:true}));
  });
}
const view={longitude:117.12,latitude:24.22,heading:0,hfov:60,range_m:800,obstruction:'clear'};
const row={version:1,source_id:'station',extractor_id:'det',entity_id:'zone',metric:'smoke_detected',
  threshold:null,source:'camera',max_age_seconds:3600,bound:true,business_keys:['fire']};

test('camera viewing limits are optional, validated, reread after save and removable',async t=>{
  const saved=[], data={supports_camera_view:true,release_id:'current',sources:[{id:'station',name:'东山摄像头'}],
    extractors:[{id:'det',name:'烟雾检测'}],entities:[{id:'zone',name:'东山'}],
    businesses:[{key:'fire',name:'火情核验',smoke:true}],grants:[row]};
  let mismatch=false;
  await mount(t,Management,{base:'/app',onSaved(){},requestJSON:async(url,init)=>{
    if(url==='/app/automation')return {enabled:true};
    assert.equal(url,'/app/observation-grants');
    if(init.method==='PUT'){
      const {release_id,camera_view,...next}=JSON.parse(init.body);
      saved.push({release_id,camera_view});
      data.grants=[{...next,version:next.version+1}];
      if(camera_view)data.grants[0].camera_view=mismatch?{...camera_view,heading:95}:{...camera_view};
    }
    return structuredClone(data);
  }});
  await click('智能体管理');await click('监测来源');await click('修改');
  assert.equal(button('保存来源').disabled,false);
  assert.equal(find('[aria-label="经度"]'),null);
  await click(find('.ia-sight input'));
  assert.ok(button('保存来源').disabled);
  for(const [name,value] of [['经度',117.12],['纬度',24.22],['朝向（°）',360],['水平视场角（°）',60],
    ['有效距离（米）',800]])await fill(name,value);
  assert.ok(button('保存来源').disabled);
  await fill('朝向（°）',0);
  for(const [name,invalid,correct] of [['经度',181,117.12],['纬度',-91,24.22],['水平视场角（°）',0,60],
    ['有效距离（米）',100001,800]]){
    await fill(name,invalid);assert.ok(button('保存来源').disabled);await fill(name,correct);
  }
  await fill('目标方向遮挡','clear');
  await click('保存来源');
  assert.deepEqual(saved[0],{release_id:'current',camera_view:view});
  assert.match(find('.ia-grant').textContent,/朝向 0°.*有效距离 800 米.*无遮挡/);
  await click('修改');
  assert.equal(find('[aria-label="有效距离（米）"]').value,'800');
  await fill('经度',117.15);
  assert.equal(find('[aria-label="目标方向遮挡"]').value,'unknown');
  await click(find('.ia-sight input'));await click('保存来源');
  assert.equal(saved[1].camera_view,null);
  assert.doesNotMatch(find('.ia-grant').textContent,/视场角/);
  data.grants[0].camera_view=view;
  await click('关闭');await click('智能体管理');await click('监测来源');await click('修改');
  mismatch=true;
  await click('保存来源');
  assert.match(find('[role=alert]').textContent,/无法核对/);
});

test('dispatch displays the reason and distinguishes the initial camera from alternative views',async t=>{
  const at='2026-12-15T03:08:00Z';
  const evidence=[
    {name:'东山摄像头',coverage:'inside',basis:'距离 560 米，无遮挡',text:'疑似烟雾',at},
    {name:'北坡摄像头',coverage:'blocked',basis:'目标方向存在遮挡',text:'疑似烟雾',at,origin:true},
    {name:'溪边摄像头',coverage:'unknown',basis:'缺少坐标',text:'无法核实',at}];
  await mount(t,Coordination,{base:'/case',draft:{note:''},hold(){},
    task:{can_handle:true,status:'in_progress',coordination:{stage:'dispatch'},version:5},
    requestJSON:async()=>({available:false,actions:[],version:5,
      supplement:{choice:'camera',title:'查看东山摄像头',reason:'核对其他机位',evidence}})});
  const lines=document.querySelectorAll('.ia-supplement>div');
  assert.match(lines[0].textContent,/东山摄像头.*预计可见.*距离 560 米，无遮挡.*11:08:00/);
  assert.match(lines[1].textContent,/北坡摄像头.*报警来源.*有遮挡.*目标方向存在遮挡/);
  assert.match(lines[2].textContent,/溪边摄像头.*视野待核.*缺少坐标/);
});
