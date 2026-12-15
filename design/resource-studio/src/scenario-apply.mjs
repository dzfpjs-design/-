import {addReportCandidates, currentCandidateMaterial} from './report-candidate-draft.mjs';

export async function prepareScenarioDraft({plan, chosen, workspace, materials, request}) {
 const bundle=plan?.bundle;
 if(!currentCandidateMaterial(bundle,materials,'ready'))throw Error('资料已更新，请重新提取业务。');
 if(workspace.businessCandidates)throw Error('已有一份业务建议，请先核对。');
 const preview=await request('/setup/candidates/preview',{method:'POST',body:JSON.stringify(bundle)});
 const added=addReportCandidates(workspace,bundle,preview,chosen,materials,'ready');
 if(!added.added.length)throw Error('所选业务已经存在，原有流程已保留。');
 const groups=plan.groups.map(g=>({name:g.name,keys:g.keys.filter(k=>bundle.candidates.some(c=>c.key===k))}))
   .filter(g=>g.keys.length);
 return {added,groups};
}
