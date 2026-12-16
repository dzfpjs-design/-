import {attachConfigurationWire,savedConfigurationWire} from './configuration-numeric-wire.mjs';
const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const object=value=>value&&typeof value==='object'&&!Array.isArray(value);
function checkStoredWire(row){if(row.configuration_wire!==undefined)attachConfigurationWire({revision:row.revision,configuration:row.configuration},row.configuration_wire);return row;}
function serverCacheRow(saved){const wire=savedConfigurationWire(saved);return {revision:saved.revision,pending:false,configuration:saved.configuration,...(wire!==null?{configuration_wire:wire}:{})};}
function draftJSON(row){if(row.configuration_wire===undefined)return JSON.stringify(row);checkStoredWire(row);return '{'+Object.entries(row).map(([key,value])=>JSON.stringify(key)+':'+(key==='configuration'?row.configuration_wire:JSON.stringify(value))).join(',')+'}';}
export const draftOutboxKey=(key,owner)=>{if(!uuid.test(owner))throw Error('页面草稿身份无法核对，原记录保留。');return key+':outbox:'+owner;};
export const draftPointerKey=key=>key+':outbox-pointer';
function readPlainDraft(storage,key){const raw=storage.getItem(key);if(raw==null)return null;let row;try{row=JSON.parse(raw);}catch{throw Error('本地草稿恢复记录损坏，原记录保留，请恢复存储后重试。');}if(!object(row)||!Number.isSafeInteger(row.revision)||row.revision<0||typeof row.pending!=='boolean'||!object(row.configuration)||(row.draft_owner!==undefined&&(!uuid.test(row.draft_owner)||!Number.isSafeInteger(row.draft_generation)||row.draft_generation<1)))throw Error('本地草稿恢复记录无法核对，原记录保留。');return checkStoredWire(row);}
export function readDraftRecord(storage,key){const row=readPlainDraft(storage,key);if(!row?.draft_owner)return row;const raw=storage.getItem(key+':resolved:'+row.draft_generation);if(raw==null)return row;let marker;try{marker=JSON.parse(raw);}catch{throw Error('草稿处理标记损坏，原人稿保留。');}if(!['restore','server'].includes(marker?.choice)||!sameDraftGeneration(row,marker.original))throw Error('草稿处理代际无法核对，原人稿保留。');return {...row,pending:false,recovery_choice:marker.choice};}
export function sameDraftGeneration(a,b){return !!a&&!!b&&a.draft_owner===b.draft_owner&&a.draft_generation===b.draft_generation&&a.revision===b.revision&&a.pending===b.pending&&JSON.stringify(a.configuration)===JSON.stringify(b.configuration)&&a.configuration_wire===b.configuration_wire;}
export async function withDraftCacheLock(key,operation,locks=globalThis.navigator?.locks){if(!locks?.request)throw Error('当前浏览器无法安全协调草稿，请使用支持本地锁的浏览器；人稿保留，未提交到服务器。');return locks.request(key+':cache-lock',{mode:'exclusive'},operation);}
export function readDraftRecovery(storage,key,tabStorage){
 const pointer=tabStorage?.getItem(draftPointerKey(key));let own=null;
 if(pointer){if(!pointer.startsWith(key+':outbox:'))throw Error('当前页面草稿来源无法核对，原记录保留。');own=readDraftRecord(storage,pointer);if(!own)throw Error('当前页面草稿恢复记录缺失，请恢复存储；不会改用另一页的稿件。');if(pointer!==draftOutboxKey(key,own.draft_owner))throw Error('页面草稿范围无法核对，原记录保留。');}
 const shared=readDraftRecord(storage,key),candidates=[];
 const add=row=>{if(row?.pending&&!candidates.some(item=>sameDraftGeneration(item,row)))candidates.push(row);};
 add(own);add(shared);
 if(typeof storage.key==='function')for(let i=0;i<storage.length;i++){const name=storage.key(i);if(name?.startsWith(key+':outbox:')&&uuid.test(name.slice((key+':outbox:').length)))add(readDraftRecord(storage,name));}
 // A rapid follow-up edit may have advanced the per-tab outbox while
 // the shared copy still refers to an earlier save from that same tab.
 const newer=row=>row?.draft_owner&&candidates.find(other=>
   other.draft_owner===row.draft_owner&&other.draft_generation>row.draft_generation);
 for(let i=candidates.length-1;i>=0;i--)if(newer(candidates[i]))candidates.splice(i,1);
 const preferred=own?.pending?own:shared?.pending?shared:null;
 const local=newer(preferred)||preferred||candidates[0]||null;
 return {local,source:own?.pending?'own':local?'shared':null,own,shared,candidates};
}

export function stageOwnedDraft(storage,tabStorage,key,row){checkStoredWire(row);const outbox=draftOutboxKey(key,row.draft_owner),current=readDraftRecord(storage,outbox);if(current&&current.draft_generation>row.draft_generation)throw Error('页面草稿代际已变化，未覆盖较新的输入。');if(current?.recovery_choice&&row.draft_generation<=current.draft_generation)throw Error('此稿已经被明确处理，旧页面结果不能重新提交；原稿备份保留。');const raw=draftJSON(row);storage.setItem(outbox,raw);if(storage.getItem(outbox)!==raw)throw Error('本页草稿写入后读回不一致，输入仍保留，未提交服务器。');tabStorage?.setItem(draftPointerKey(key),outbox);return row;}
export function claimSharedDraft(storage,key,row){const current=readDraftRecord(storage,key);if(current?.pending&&current.draft_owner!==row.draft_owner){const error=Error('另一页面还有未提交的修改；两份人稿均保留。请在原页面处理后继续。');error.status=409;error.code='DRAFT_CACHE_CONFLICT';throw error;}if(current?.draft_owner===row.draft_owner&&current.draft_generation>row.draft_generation)throw Error('共享草稿代际已变化，原输入保留。');storage.setItem(key,draftJSON(row));return row;}
export function acknowledgeOwnedDraft(storage,tabStorage,key,owner,sentGeneration,savedRevision,saved=null){const outbox=draftOutboxKey(key,owner),current=readDraftRecord(storage,outbox);if(!current||current.draft_owner!==owner||current.draft_generation<sentGeneration)throw Error('服务器已保存，但本页恢复记录无法核对；请保留输入并重新核对。');if(current.recovery_choice)throw Error('此稿已经被明确处理，已阻止旧页面继续提交；原稿备份保留。');const row={...current,revision:savedRevision,pending:current.draft_generation!==sentGeneration,...(saved&&current.draft_generation===sentGeneration?{configuration:saved.configuration,...(savedConfigurationWire(saved)!==null?{configuration_wire:savedConfigurationWire(saved)}:{})}:{})};stageOwnedDraft(storage,tabStorage,key,row);const shared=readDraftRecord(storage,key);if(shared?.draft_owner===owner&&shared.draft_generation<=row.draft_generation)storage.setItem(key,draftJSON(row));else if(!shared?.pending&&(!shared||shared.revision<=savedRevision))storage.setItem(key,draftJSON(row));return row;}
export async function adoptSavedDraft(storage,key,saved,locks=globalThis.navigator?.locks){if(!Number.isSafeInteger(saved?.revision)||!object(saved.configuration))throw Error('服务器配置无法核对，原稿保留。');return withDraftCacheLock(key,()=>{const existing=readDraftRecord(storage,key);if(existing?.pending)return {preservedPending:true,owner:existing.draft_owner||null};if(existing&&existing.revision>saved.revision)throw Error('本机已经读取较新的服务器配置，未用旧回执覆盖。');const raw=draftJSON(serverCacheRow(saved));storage.setItem(key,raw);if(storage.getItem(key)!==raw)throw Error('服务器配置已保存，但本页缓存未可靠读回，原回执保留。');return {preservedPending:false};},locks);}
export async function resolveDraftRecovery(storage,tabStorage,key,original,saved,useLocal,locks=globalThis.navigator?.locks,prepare){
 return withDraftCacheLock(key,()=>{
  const location=original.draft_owner?draftOutboxKey(key,original.draft_owner):key;
  const current=readDraftRecord(storage,location);
  if(!sameDraftGeneration(current,original))throw Error('待恢复稿件已被另一页面更新，请重新读取核对；原输入保留。');
  const shared=readDraftRecord(storage,key);
  const ownsShared=sameDraftGeneration(shared,original)||!!(original.draft_owner&&
    shared?.draft_owner===original.draft_owner&&shared.draft_generation<original.draft_generation);
  if(useLocal&&shared?.pending&&!ownsShared){
   const error=Error('另一页面还有未提交稿，当前稿与另一页均保留；请先处理原页面。');
   error.status=409;throw error;
  }
  storage.setItem(key+':recovery-backup:'+crypto.randomUUID(),draftJSON(original));
  if(useLocal)prepare?.();
  if(location!==key)storage.setItem(location+':resolved:'+original.draft_generation,
    '{"original":'+draftJSON(original)+',"choice":'+JSON.stringify(useLocal?'restore':'server')+'}');
  if(ownsShared||!shared?.pending)storage.setItem(key,draftJSON(serverCacheRow(saved)));
  return {preservedForeign:!!shared?.pending&&!ownsShared};
 },locks);
}
