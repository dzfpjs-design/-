import test from 'node:test';
import assert from 'node:assert/strict';
import {cueViewport} from '../src/industry-review-viewport.mjs';

test('Show the entire plume, including thin and edge-adjacent regions',()=>{
  for(const side of [.001,.2,.35,.515,.7,.91,1]){
    for(const x of [0,(1-side)/2,1-side]){
      for(const box of [[x,.01,x+side,.08],[.93,x,1,x+side]]){
        const {scale,x:dx,y:dy}=cueViewport(box);
        assert.ok(scale>=1&&scale<=4);
        assert.ok(box[0]*scale+dx>=-1e-9&&box[1]*scale+dy>=-1e-9);
        assert.ok(box[2]*scale+dx<=1+1e-9&&box[3]*scale+dy<=1+1e-9);
      }
    }
  }
  assert.equal(cueViewport([.41,.23,.45,.27]).scale,4);
  assert.equal(cueViewport([.28,.01,.68,.11]).scale,2);
});
