import {stableStringify} from './content-signature.js';

const valid = value => /^[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12}$/i.test(value);
const prefix = account => 'ga-publish:' + encodeURIComponent(account.workspace_id)
  + ':' + encodeURIComponent(account.user_id) + ':';

export function pendingPublications(account) {
  const start = prefix(account);
  const matches = [];
  const store = window.localStorage;
  for (let i=0; i<store.length; i++) {
    const key = store.key(i);
    if (!key?.startsWith(start) || !/^[a-f\d]{64}$/.test(key.slice(start.length))) continue;
    const id = store.getItem(key);
    if (valid(id)) matches.push({key,id});
  }
  return matches;
}

// Keep only a fingerprint and an opaque request number, never the form,
// assignees, evidence, or any authority to submit on the user's behalf.
export async function publicationAttempt(account, path, body) {
  const bytes = new TextEncoder().encode(stableStringify([path,body]));
  const hash = await crypto.subtle.digest('SHA-256',bytes);
  const key = prefix(account)+Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
  const store = window.localStorage;
  let id = store.getItem(key);
  if (!id) {
    id = crypto.randomUUID();
    store.setItem(key,id);
  }
  if (!valid(id) || store.getItem(key)!==id) throw Error('无法保存发布记录，请重新打开工作区。');
  return {key,id};
}

export function acknowledgePublication(attempt) {
  if (!attempt) return;
  const {key,id} = attempt;
  if (window.localStorage.getItem(key)===id) window.localStorage.removeItem(key);
}
