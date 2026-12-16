import assert from 'node:assert/strict';

// The task drawer also reads the work queue, advice and media for the selected
// task. Only the supplied instance and task records have these read routes.
export function taskDrawerRead(url,options,account,instance,tasks,{media=true}={}){
 const response=(value,status=200)=>{
  assert.equal(options.method||'GET','GET');
  assert.equal(options.body,undefined);
  assert.equal(new Headers(options.headers).get('X-Workspace-ID'),account.workspace_id);
  return Response.json(value,{status});
 };
 const queue='/api/workspace/instances/'+instance.id+'/open-tasks';
 if(url.pathname===queue){
  const business_id=url.searchParams.get('business_id');
  assert.ok(url.search==='?offset=0&limit=5'||tasks.some(t=>url.search==='?offset=0&limit=5&business_id='+t.business_id));
  const items=tasks.filter(t=>t.status==='workflow_waiting'&&(!business_id||t.business_id===business_id))
   .map(({id,instance_id,instance_release_id,business_id,business_name,title,status})=>({
    id,instance_id,instance_release_id,business_id,business_name,title,status,stages:[],signal_rank:0,deadline:null,
   }));
  return response({instance_id:instance.id,release_id:tasks[0].instance_release_id,business_id,items,offset:0,has_more:false});
 }
 for(const task of tasks){
  const base='/api/workspace/tasks/'+task.id;
  if(url.pathname+url.search===base+'/business-advice/context'){
   return response({detail:'此任务尚未配置业务建议。'},409);
  }
  if(url.pathname+url.search===base+'/business-advice/preparations'){
   return response({schema:'same-goal-advice-operation-v302/list',task_id:task.id,records:[]});
  }
  if(!media)continue;
  const scope={task_id:task.id,instance_id:task.instance_id,release_id:task.instance_release_id,business_id:task.business_id};
  if(url.pathname+url.search===base+'/pixel-results'){
   return response({schema:'workflow-pixel-results-v250',...scope,pixel_pair_snapshot:null,records:[]});
  }
  if(url.pathname+url.search===base+'/sounds'){
   return response({schema:'task-sound-results-v1',...scope,sound_snapshots:[],records:[],
    review_access:{allowed:false,reason:'此任务没有原音。',current_step_name:null}});
  }
 }
 return null;
}
