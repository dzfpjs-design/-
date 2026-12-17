// Isolated dispatcher rendering. Gateway authorization and receipts use PostgreSQL integration tests.
import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,writeFile,rm} from 'node:fs/promises';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {join} from 'node:path';
import React,{act} from 'react';
import {JSDOM} from 'jsdom';
import {build} from 'vite';

test('dispatcher checks the round trip, confirms only that plan and sees lost-link recovery',async t=>{
  const project=fileURLToPath(new URL('..',import.meta.url));
  const dir=await mkdtemp(join(project,'.test-route-'));
  const dom=new JSDOM('<main></main>',{url:'https://desk.invalid/setup/'});
  const {window}=dom;
  Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
  const {createRoot}=await import('react-dom/client');
  const root=createRoot(document.querySelector('main'));
  t.after(async()=>{
    await act(async()=>root.unmount());
    dom.window.close();
    await rm(dir,{recursive:true,force:true});
  });
  const built=await build({root:project,configFile:false,logLevel:'error',build:{
    ssr:join(project,'src/IndustryCoordination.jsx'),write:false,minify:false
  }});
  const entry=join(dir,'coordination.mjs');
  await writeFile(entry,built.output.find(part=>part.isEntry).code);
  const {Coordination}=await import(pathToFileURL(entry));
  const task={version:5,can_handle:true,status:'in_progress',coordination:{stage:'dispatch'}};
  const route={outbound:['北岗','山口','二号坡'],inbound:['二号坡','北岗'],battery_pct:71,
    measured_at:'2026-12-16T03:15:10Z',duration_seconds:260,observation_seconds:60,distance_m:2280,
    offset_m:7,reserve_seconds:100,margin_seconds:140};
  let current={available:true,version:5,status:'planned',device_name:'北站',message:'航线已核对',
    actions:['start','finish'],route,route_token:'a'.repeat(64)};
  const sent=[];
  const props={task,base:'',hold:()=>{},draft:{note:''},run:(...args)=>sent.push(args),
    requestJSON:async()=>current};
  await act(async()=>root.render(React.createElement(Coordination,props)));
  const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent===name);
  const content=document.querySelector('[aria-label="往返航线"]').textContent;
  assert.match(content,/北岗 → 山口 → 二号坡/);
  assert.match(content,/二号坡 → 北岗/);
  assert.match(content,/富余 140 秒/);
  assert.deepEqual(sent,[]);
  await act(async()=>button('确认起飞').click());
  assert.deepEqual(sent,[['start',current.route_token]]);
  current={...current,status:'flying',actions:[],message:'飞行连接中断',route:{alert:true}};
  await act(async()=>button('更新状态').click());
  assert.equal(document.querySelector('[role=alert]').textContent,'飞行连接中断');
  assert.equal(button('确认起飞'),undefined);
  assert.equal(button('返航'),undefined);
  current={...current,actions:['return'],message:'电量不足'};
  await act(async()=>button('更新状态').click());
  assert.ok(button('返航'));
  assert.equal(sent.length,1);
});
