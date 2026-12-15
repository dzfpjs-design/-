// Usernames are login identifiers. Prefer an explicit display name or a role.
export function safePerson(value) {
  const name = typeof value === 'string' ? value.trim() : '';
  if (/测试|演练|模拟|账号|联调|验收|试用|示例|试办|代填/.test(name)) return '';
  return /^[\p{Script=Han}·]{1,20}$/u.test(name) ||
    /^[A-Z][a-z]+(?:[ '-][A-Z][a-z]+){1,4}$/.test(name) ? name : '';
}

export function roleName(role) {
  return ({admin:'管理员',operator:'工作人员',viewer:'查看人员'})[role] || '工作人员';
}

export function memberLabel(member,account,options) {
  const label = row => safePerson(row.display_name || row.name) || roleName(row.role);
  const name = label(member);
  const peers = options.filter(row=>label(row)===name).sort((a,b)=>a.id.localeCompare(b.id));
  const suffix = peers.length>1 ? ' '+(peers.findIndex(row=>row.id===member.id)+1) : '';
  return name + suffix + (member.id===account.user_id?'（本人）':'');
}

// Retain the original workspace IDs. Old environment suffixes are not part
// of the business name. Distinguish collisions in the selector.
export function workspaceLabels(spaces) {
  const labels=spaces.map(({name})=>{
    const short=name.trim().replace(/^【(?:测试|联调|演练)】\s*/u,'')
      .replace(/(?:界面验证|联调验证)\s*(?:[·・-]\s*)?独立工作区$/u,'')
      .replace(/(?:[·・-]\s*)?(?:接入测试|端到端|测试|试用|演练|联调)$/u,'').trim();
    return short||name;
  });
  return spaces.map((space,i)=>{
    const label=labels[i];
    const peers=spaces.filter((_,j)=>labels[j]===label).map(x=>x.id).sort();
    return {...space,name:label+(peers.length>1?'（'+(peers.indexOf(space.id)+1)+'）':'')};
  });
}
