import test from 'node:test';
import assert from 'node:assert/strict';
import {delayLabel,onsetDelay} from '../src/fire-onset-delay.mjs';

test('concise display distinguishes exact minutes, sub-decisecond and near-minute delays',()=>{
  for(const [seconds,expected] of [[0,'0 秒'],[.000001,'<0.1 秒'],[.099999,'<0.1 秒'],[.1,'0.1 秒'],
    [2.243,'2.2 秒'],[2.89,'2.9 秒'],[59.999999,'<60 秒'],[60,'60 秒'],[60.000001,'>60 秒'],[60.051,'60.1 秒']]){
    assert.equal(delayLabel(seconds),expected);
  }
});

const at='2026-04-01T23:59:59.411120+08:00';
const record={
  opening:true,
  frames:[{label:'clear', at:'2026-04-01T23:59:58.111+08:00'}, {label:'smoke',at}],
  clear_at:'2026-04-01T23:59:58.111+08:00',
  smoke_at:at,alarm_at:'2026-04-01T15:59:59.912Z',posted_at:'2026-04-02T00:00:01.41112+08:00',
  display_role:'admin',shown_at:'2026-04-02T00:00:03+08:00',
  assigned_shown_at:'2026-04-01T16:00:59.411121Z'
};

test('elapsed time starts at the reviewed photo and ends at the duty receipt across midnight',()=>{
  assert.deepEqual(onsetDelay(record),{total:60.000001,untilPosted:2,afterPosted:58.000001});
  const exact={...record,assigned_shown_at:'2026-04-02T00:00:59.411120+08:00'};
  assert.equal(onsetDelay(exact).total,60);
  assert.equal(onsetDelay({...exact,assigned_shown_at:'2026-04-02T00:00:59.411119+08:00'}).total,59.999999);
});

test('an admin receipt cannot replace a duty receipt, including legacy and merged records',()=>{
  const prior={...record,assigned_shown_at:undefined};
  assert.equal(onsetDelay(prior),null);
  assert.equal(onsetDelay({...record,opening:false}),null);
  assert.equal(onsetDelay({...prior,display_role:'assigned',shown_at:null}),null);
  assert.deepEqual(onsetDelay({...prior,display_role:'assigned',shown_at:record.posted_at}),
    {total:2,untilPosted:2,afterPosted:0});
});

test('no automatic timing for unmarked, rescinded, moved or mismatched evidence',()=>{
  for(const frames of [[],[{label:'clear',at}],[{label:'other',at}],[{label:'uncertain',at}],
    [{label:null,at}], [{label:'smoke',at,needs_review:true}], [{label:'smoke',at:record.clear_at},...record.frames]]){
    assert.equal(onsetDelay({...record,frames}),null);
  }
  assert.equal(onsetDelay({...record,smoke_at:record.alarm_at}),null);
  assert.equal(onsetDelay({...record,clear_at:null}).total,60.000001);
});

test('reject missing, invalid or reversed clocks without clamping elapsed time',()=>{
  for(const field of ['smoke_at','alarm_at','posted_at','assigned_shown_at']){
    for(const value of [null, 'invalid','2026-02-30T00:00:01Z','2026-04-02T00:00:02']){
      assert.equal(onsetDelay({...record,[field]:value}),null);
    }
  }
  for(const change of [{clear_at:at},{alarm_at:at},{posted_at:at},{assigned_shown_at:record.alarm_at}]){
    assert.equal(onsetDelay({...record,...change}),null);
  }
});
