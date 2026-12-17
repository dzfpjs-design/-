import test,{before,after} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import React,{act} from 'react';
import {build} from 'vite';
import {JSDOM} from 'jsdom';

let dir,dom,createRoot,Review,DeskPhoto;
before(async()=>{
  const project=fileURLToPath(new URL('..',import.meta.url));
  dir=await mkdtemp(join(project,'.test-video-review-'));
  dom=new JSDOM('<main></main>',{url:'https://local.invalid/'});
  const {window}=dom;
  Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
  window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  ({createRoot}=await import('react-dom/client'));
  const entry=join(dir,'entry.js'),bundle=join(dir,'camera.mjs');
  await writeFile(entry,"export {default as Review} from '../src/IndustryVideoReview.jsx'; export {DeskPhoto} from '../src/IndustryDesk.jsx';");
  const {output}=await build({root:project,configFile:false,logLevel:'error',
    plugins:[{name:'test-desk-photo',transform(code,id){
      if(id.endsWith('/IndustryDesk.jsx'))return code+'\nexport {Photo as DeskPhoto};';
    }}],
    build:{ssr:entry,write:false,minify:false,rollupOptions:{output:{inlineDynamicImports:true}}}});
  await writeFile(bundle,output.find(part=>part.isEntry).code);
  ({Review,DeskPhoto}=await import(pathToFileURL(bundle)));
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

const frame=i=>({id:'frame-'+i,at:'2026-02-07T14:20:10Z',subject:'东坡',score:.72,reason:'注意云雾干扰',label:null,field:'现场未发现异常'});
const origin='/industry-apps/app/video-watch/grant/review';
const Photo=({url,label})=>React.createElement('img',{src:url,alt:label});
const loaded=()=>act(async()=>find('img').dispatchEvent(new window.Event('load')));
function setup(t,options={}){
  const calls=[];
  const frames=Array.from({length:options.count??2},(_,i)=>frame(i));
  let version=1,active=!!options.active,learning=options.learning,previous=options.previous;
  async function requestJSON(url,init){
    const body=init?.body&&JSON.parse(init.body);
    calls.push({url,body});
    if(!body){
      if(options.failLoad){options.failLoad=false;throw new Error('detail');}
      const {searchParams:q}=new URL(url,'https://local.invalid');
      const reviewed=frames.filter(item=>item.label);
      const pending=frames.filter(item=>!item.label);
      const start=Number(q.get('offset'));
      return {pending:pending.length,reviewed:reviewed.length,version,active,learning,previous,
        frames:(q.get('view')==='reviewed'?reviewed:pending).slice(start,start+20).map(f=>({...f})),
        candidate:options.candidate&&{...options.candidate,active},note:''};
    }
    assert.equal(body.version,version);assert.equal(url,origin);
    if(options.failSave){options.failSave=false;throw Error('private');}
    if(options.denied){options.denied=false;throw Object.assign(Error('denied'),{status:403});}
    version++;
    if(body.action==='label')frames.find(item=>item.id===body.frame_id).label=body.label;
    else if(body.action==='authorize')learning=true;
    else if(body.action==='revoke'){learning=false;active=false;}
    else if(body.action==='rollback'){active=!!previous;previous=false;}
    else active=body.action==='publish';
    return {ok:true};
  }
  return {calls,run:()=>mount(t,Review,{Photo:options.requestFile?DeskPhoto:Photo,requestFile:options.requestFile,
    requestJSON,setBusy:()=>{},row:{grant_id:'grant'},url:'/industry-apps/app/video-watch'})};
}

test('open on demand, review only a loaded image, correct a saved decision',async t=>{
  const {calls,run}=setup(t);
  await run();
  assert.equal(calls.length,0);
  await click('画面复核与抽查');
  assert.equal(calls[0].url,origin+'?view=pending');
  assert.equal(find('img').getAttribute('src'),origin+'/frame-0');
  assert.ok(button('有烟').disabled);
  assert.ok(find('main').textContent.includes('现场未发现异常'));
  await loaded();await click('看不清');
  assert.equal(calls[1].body.label,'uncertain');
  assert.equal(find('img').getAttribute('src'),origin+'/frame-1');
  await click('已复核 1');
  await loaded();
  assert.ok(button('看不清').disabled);
  await click('未见烟');
  assert.equal(button('未见烟').getAttribute('aria-pressed'),'true');
  await click('收起画面复核');await click('画面复核与抽查');await click('已复核 1');
  assert.equal(button('未见烟').getAttribute('aria-pressed'),'true');
  assert.equal(calls.filter(c=>c.body).length,2);
});
test('go to the next page and return after the last pending record is labelled',async t=>{
  const {calls,run}=setup(t,{count:21});
  await run();await click('画面复核与抽查');
  for(let i=0;i<20;i++)await click('下一张');
  assert.equal(calls.at(-1).url,origin+'?view=pending&offset=20');
  assert.ok(button('下一张').disabled);
  await loaded();await click('有烟');
  assert.equal(find('img').getAttribute('src'),origin+'/frame-19');
  assert.equal(calls.at(-1).url,origin+'?view=pending');
});
test('retain exact command when save result is unknown',async t=>{
  const {calls,run}=setup(t,{failLoad:true,failSave:true});
  await run();await click('画面复核与抽查');
  await click('重新读取');await loaded();await click('有烟');
  assert.ok(button('未见烟').disabled);
  assert.ok(!find('main').textContent.includes('private'));
  await click('重试保存');
  const writes=calls.filter(call=>call.body);
  assert.equal(writes.length,2);
  assert.ok(writes[0].body.request_id);
  assert.deepEqual(writes[0],writes[1]);
  assert.ok(button('已复核 1'));
});
const candidate={recommended:true,baseline_hits:5,candidate_hits:7,baseline_false:2,candidate_false:1,
  holdout_positive:8,holdout_negative:10,train_positive:12,train_negative:12};
test('publication requires recommendation and confirmation, rollback also confirms',async t=>{
  const {calls,run}=setup(t,{count:0,candidate,learning:true});
  await run();await click('画面复核与抽查');
  assert.ok(find('main').textContent.includes('暂无待复核画面'));
  await click('启用补查方案');await click('取消');assert.ok(!calls.some(c=>c.body));
  await click('启用补查方案');await click('确认启用');
  assert.equal(calls.find(c=>c.body).body.action,'publish');
  assert.ok(!button('启用补查方案'));
  await click('退回原方案');await click('确认退回');
  assert.equal(calls.filter(c=>c.body).at(-1).body.action,'rollback');
});
test('no publish control for candidate without approval',async t=>{
  const {run}=setup(t,{learning:true,candidate:{...candidate,recommended:false}});
  await run();await click('画面复核与抽查');
  assert.ok(!button('启用补查方案'));
});
test('learning is opt-in, authorized and revoked independently of saved labels',async t=>{
  const {calls,run}=setup(t,{candidate});
  await run();await click('画面复核与抽查');
  assert.ok(!button('启用补查方案'));
  await loaded();await click('有烟');
  await click('允许本机学习');await click('取消');
  assert.equal(calls.filter(c=>c.body).length,1);
  await click('允许本机学习');await click('确认允许');
  await click('启用补查方案');await click('确认启用');
  await click('撤销学习授权');await click('取消');assert.ok(button('退回原方案'));
  await click('撤销学习授权');await click('确认撤销');
  assert.ok(button('允许本机学习'));assert.ok(button('已复核 1'));
  assert.ok(!button('退回原方案'));assert.ok(!button('启用补查方案'));
  const writes=calls.filter(c=>c.body).map(c=>c.body);
  assert.deepEqual(writes.map(c=>c.action),['label','authorize','publish','revoke']);
  assert.deepEqual(writes.map(c=>c.version),[1,2,3,4]);
  assert.equal(new Set(writes.map(c=>c.request_id)).size,4);
});
test('rollback names the previous revision and refreshes the active status',async t=>{
  const {calls,run}=setup(t,{active:true,previous:true,learning:true,candidate});
  await run();await click('画面复核与抽查');
  assert.ok(!button('退回原方案'));
  await click('退回上一版');await click('确认退回');
  assert.equal(calls.find(c=>c.body).body.action,'rollback');
  assert.ok(button('退回原方案'));
  assert.equal(find('[role=status]').textContent,'已回退');
});
test('desk photo supports direct votes, safe retry and removal on access denial',async t=>{
  const requests=[];
  const requestFile=async url=>{requests.push(url);return {blob:async()=>new Blob(['image'])};};
  const {calls,run}=setup(t,{requestFile,failSave:true,denied:true});
  await run();await click('画面复核与抽查');
  const open=async()=>{
    await loaded();
    await click(find('[aria-label="放大查看归档画面"]'));
    assert.ok(find('dialog').open);
    assert.ok(!find('dialog .ivr-vote'));
    await act(async()=>find('dialog img').dispatchEvent(new window.Event('load')));
  };
  await open();await click(find('dialog .ivr-vote button'));
  assert.ok(!find('dialog').open);assert.ok(find('.ivr-verdict button').disabled);
  await click('重试保存');
  assert.ok(!find('img'));assert.ok(!button('重试保存'));
  await click('重新读取');await click('下一张');
  await open();await click(find('dialog .ivr-vote button:nth-child(2)'));
  const writes=calls.filter(c=>c.body).map(c=>c.body);
  assert.deepEqual(writes[0],writes[1]);
  assert.equal(writes[2].frame_id,'frame-1');assert.equal(writes[2].label,'clear');
  assert.ok(!find('dialog').open);assert.ok(button('已复核 1'));
  assert.equal(requests.at(-1),origin+'/frame-0');
});

test('spot checks hide scores, save a separate verdict, filter and request a new camera read',async t=>{
  let label=null,version=0,until=null,checked=false;
  const calls=[];
  async function requestJSON(url,init){
    const body=init?.body&&JSON.parse(init.body);
    if(body){
      calls.push(body);
      assert.equal(body.version,version++);
      if(body.action==='start_sampling')until='2027-01-01T01:00:00Z';
      if(body.action==='spot_label')label=body.label;
      return {ok:true};
    }
    const view=new URL(url,'https://local.invalid').searchParams.get('view');
    const present=until&&(!label?view==='spot':view==='checked'||view==='missed');
    return {pending:0,reviewed:0,spot:until&&!label?1:0,checked:+!!label,missed:+!!label,version,
      sampling:{token:'scope',until,smoke:+!!label,clear:0,unsure:0},
      frames:present?[{...frame(3),spot:true,label,field:null,window_closed:true}]:[]};
  }
  await mount(t,Review,{Photo,row:{grant_id:'grant'},url:'/industry-apps/app/video-watch',requestJSON,
    setBusy:()=>{},check:async()=>{checked=true;return true;}});
  await click('画面复核与抽查');await click('未报警抽查');
  await click('开启抽查');await click('取消');
  assert.equal(calls.length,0);
  await click('开启抽查');await click('确认开启');
  assert.equal(calls[0].consent,'scope');
  assert.equal(find('img').getAttribute('src'),origin+'/spot/frame-3');
  assert.doesNotMatch(find('main').textContent,/分值|注意云雾|允许本机学习/);
  await loaded();await click('有烟');
  assert.equal(calls[1].action,'spot_label');
  assert.equal(calls[1].frame_id,'frame-3');
  await click('有烟 1');
  assert.match(find('main').textContent,/10 分钟内/);
  await click('复查当前画面');
  assert.ok(checked);
});

test('follow-ups have blind labels, survive reopening, and can veto a learned rule',async t=>{
  let label=null,version=0,checked=false;
  const calls=[];
  async function requestJSON(url,init){
    const body=init?.body&&JSON.parse(init.body);
    if(body){
      calls.push(body);
      assert.equal(body.version,version++);
      assert.equal(body.action,'hint_label');
      assert.equal(body.frame_id,'frame-2');
      label=body.label;
      return {ok:true,restored:label==='clear'};
    }
    const view=new URL(url,'https://local.invalid').searchParams.get('view');
    const present=!label?view==='hints':view==='examined'||(label==='smoke'&&view==='confirmed');
    return {pending:0,reviewed:0,spot:0,checked:0,missed:0,version,learning:true,
      blocked_by_hint:label==='clear',hint_check:{false:1},candidate:{...candidate,recommended:true},
      sampling:{token:'scope'},hints:+!label,examined:+!!label,confirmed:+(label==='smoke'),
      frames:present?[{...frame(2),hint:true,label,field:null}]:[]};
  }
  await mount(t,Review,{Photo,row:{grant_id:'grant',pending_hints:1},url:'/industry-apps/app/video-watch',
    requestJSON,setBusy:()=>{},check:async()=>{checked=true;return true;}});
  await click('画面复核与抽查 · 待核对 1 张');
  assert.equal(find('img').getAttribute('src'),origin+'/hint/frame-2');
  assert.ok(button('有烟').disabled);
  assert.doesNotMatch(find('main').textContent,/分值|注意云雾|允许本机学习/);
  await loaded();await click('有烟');
  await click('复查当前画面');
  assert.ok(checked);
  await click('收起画面复核');
  await click('画面复核与抽查 · 待核对 1 张');
  await click('有烟 1');await loaded();await click('未见烟');
  assert.match(find('main').textContent,/已恢复原补查规则/);
  await click('归档事件');
  assert.match(find('main').textContent,/已排除的画面/);
  assert.ok(!button('启用补查方案'));
  assert.equal(calls.length,2);
});
