// Server timestamps have explicit offsets and up to six fractional digits.
// Date.parse alone would silently turn a 60.000001 s interval into 60 s.
export function micros(value){
  if(typeof value!=='string')return null;
  const match=/^(\d{4}-\d\d-\d\d)(T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:\.(\d{1,6}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(value);
  if(!match)return null;
  const [,date,time,fraction='',zone]=match;
  const midnight=Date.parse(date+'T00:00:00Z');
  if(!Number.isFinite(midnight)||new Date(midnight).toISOString().slice(0,10)!==date)return null;
  const stamp=Date.parse(date+time+zone)*1000+Number(fraction.padEnd(6,'0'));
  return Number.isSafeInteger(stamp)?stamp:null;
}

export function delayLabel(seconds){
  if(seconds>0&&seconds<.1)return '<0.1 秒';
  const rounded=Math.round(seconds*10)/10;
  if(rounded===60&&seconds!==60)return seconds>60?'>60 秒':'<60 秒';
  return rounded+' 秒';
}

export function dutyDisplay(data){
  return data.assigned_shown_at??(data.display_role==='assigned'?data.shown_at:null);
}

export function reviewedOnset(data){
  // The API retains the alarm time in smoke_at even after the last mark is withdrawn.
  const alarm=micros(data.alarm_at);
  if(alarm==null||!Array.isArray(data.frames))return null;
  let previous=null,clear=null,smoke=null;
  for(const f of data.frames){
    const at=micros(f.at);
    if(f.needs_review||at==null||at>=alarm||(previous!=null&&at<=previous))return null;
    previous=at;
    if(smoke!=null)continue;
    if(f.label==='clear')clear=at;
    if(f.label==='smoke')smoke=at;
  }
  if(smoke==null||smoke!==micros(data.smoke_at))return null;
  if(data.clear_at==null)clear=null;
  else if(clear==null||clear!==micros(data.clear_at))return null;
  return {clear,smoke,alarm};
}

export function onsetDelay(data){
  const point=reviewedOnset(data);
  if(data.opening!==true||!point)return null;
  const {smoke,alarm}=point;
  const posted=micros(data.posted_at),shown=micros(dutyDisplay(data));
  if(posted==null||shown==null||alarm>posted||posted>shown)return null;
  return {
    total:(shown-smoke)/1e6,
    untilPosted:(posted-smoke)/1e6,
    afterPosted:(shown-posted)/1e6,
  };
}

// Bracket the transition on the platform receipt clock. Do not assign field
// capture times or round a late notification into the first minute.
export function delayRange(data){
  if(!onsetDelay(data))return null;
  const {clear,smoke}=reviewedOnset(data);
  const shown=micros(dutyDisplay(data));
  const lower=shown-smoke,upper=clear==null?null:shown-clear;
  const start=Math.floor(lower/100000)/10;
  const text=upper==null?(start?'至少 '+start+' 秒':'上限未知'):
    start+'–'+Math.ceil(upper/100000)/10+' 秒';
  const warning=lower>60000000?'已超过 60 秒':upper>60000000?'可能超过 60 秒':'';
  return {text,warning};
}
