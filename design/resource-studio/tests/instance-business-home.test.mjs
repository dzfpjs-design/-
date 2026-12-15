import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, rm, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import {JSDOM} from 'jsdom';
import {build} from 'vite';

test('independent task inbox filters before paging and rejects stale task navigation', async t => {
  const project = fileURLToPath(new URL('..', import.meta.url));
  const dir = await mkdtemp(join(project, '.test-inbox-'));
  t.after(() => rm(dir, {recursive:true, force:true}));
  const built = await build({root:project, configFile:false, logLevel:'error', build:{
    ssr:join(project,'src/InstanceBusinessHome.jsx'),write:false, minify:false
  }});
  const entry = join(dir,'inbox.mjs');
  await writeFile(entry, built.output.find(part => part.isEntry).code);
  const Home = (await import(pathToFileURL(entry))).default;
  const dom = new JSDOM('<main></main>');
  const {document} = dom.window;
  Object.assign(globalThis, {window:dom.window, document, IS_REACT_ACT_ENVIRONMENT:true});
  const container = document.querySelector('main');
  const root = createRoot(container);
  t.after(async () => {await act(async () => root.unmount());dom.window.close();});
  const calls = [];
  const readOpenTasks = path => new Promise((resolve,reject) => {
    const url = new URL(path,'https://inbox.invalid');
    assert.equal(url.pathname,'/workspace/instances/current/open-tasks');
    const business_id = url.searchParams.get('business_id');
    const offset = Number(url.searchParams.get('offset'));
    calls.push({business_id, offset, reject, respond(title, changes = {}) {
      resolve({instance_id:'current', release_id:'new', business_id, offset, has_more:!offset,
        items:[{instance_id:'current', instance_release_id:'prior', id:'old', business_id:business_id || 'one',
          status:'workflow_waiting', title, signal_rank:3, stages:[{name:'核查', role:'现场员'}]}], ...changes});
    }});
  });
  let opened;
  const props = {instance:{id:'current', enabled_business_ids:['one','two']}, release:{id:'new',snapshot:{
    businesses:[{id:'one',name:'业务一'}, {id:'two',name:'业务二'}]}}, tasksReady:true, tasks:Array(200).fill({
      id:'newer', instance_id:'current', status:'workflow_completed', title:'已完成'}),
    readOpenTasks, onOpen:(id,check) => {opened = {id,check};}, statuses:{workflow_waiting:'等待处理'}};
  const render = changes => act(async () => {root.render(React.createElement(Home,{...props,...changes}));});
  const click = label => act(async () => {
    const button = [...container.querySelectorAll('button')].find(el => el.textContent.includes(label));
    assert.ok(button,label);button.click();
  });
  await render();
  assert.equal(calls.length,1);
  await act(async () => calls.at(-1).respond('旧任务'));
  assert.match(container.textContent,/紧急线索旧任务.*核查 · 现场员/);
  await render({tasks:[...props.tasks]});
  assert.equal(calls.length,1);
  await click('旧任务');
  assert.equal(opened.id,'old');
  assert.equal(opened.check(),true);
  await click('下一页');
  assert.equal(calls.at(-1).offset,5);
  assert.equal(opened.check(),false);
  const late = calls.at(-1);
  await click('业务一');
  assert.equal(calls.at(-1).offset,0);
  assert.equal(calls.at(-1).business_id,'one');
  await act(async () => calls.at(-1).respond('当前业务'));
  await act(async () => late.respond('不相关'));
  assert.doesNotMatch(container.textContent,/不相关|旧任务/);
  assert.match(container.textContent,/当前业务/);
  await click('业务二');
  await act(async () => calls.at(-1).respond('其他实例',{instance_id:'wrong'}));
  assert.doesNotMatch(container.textContent,/其他实例|当前业务/);
  await click('重试');
  await act(async () => calls.at(-1).reject(new Error('network')));
  assert.match(container.textContent,/暂时无法读取待办任务/);
  await click('重试');
  await act(async () => calls.at(-1).respond('重新读取'));
  await click('重新读取');
  assert.equal(opened.check(),true);
  await render({tasksReady:false});
  assert.equal(opened.check(),false);
  assert.doesNotMatch(container.textContent,/重新读取/);
});
