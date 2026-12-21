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

export function onsetDelay(data){
  if(data.opening!==true||!Array.isArray(data.frames)||data.frames.some(f=>f.needs_review))return null;
  const smoke=micros(data.smoke_at),alarm=micros(data.alarm_at);
  const posted=micros(data.posted_at),shown=micros(dutyDisplay(data));
  if([smoke,alarm,posted,shown].includes(null)||smoke>=alarm||alarm>posted||posted>shown)return null;
  // Without a positive pre-alarm review, smoke_at falls back to the alarm itself.
  const first=data.frames.find(f=>f.label==='smoke');
  if(!first||micros(first.at)!==smoke)return null;
  if(data.clear_at!=null){
    const clear=micros(data.clear_at);
    if(clear==null||clear>=smoke)return null;
  }
  return {
    total:(shown-smoke)/1e6,
    untilPosted:(posted-smoke)/1e6,
    afterPosted:(shown-posted)/1e6,
  };
}
