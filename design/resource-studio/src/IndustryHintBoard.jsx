import React,{useEffect,useRef,useState} from 'react';
import {crop} from './IndustrySmokeFocus';
import './industry-hint-board.css';

const conditions={limited:'视野受限',wide:'大范围疑点',local:'局部疑点'};

function magnifier(frame){
  const box=frame.review_cue;
  if(!frame.hint||frame.spot||frame.label||frame.region||frame.unavailable||
      !Array.isArray(box)||box.length!==4||!box.every(Number.isFinite))return null;
  const [l,t,r,b]=box;
  if(!(0<=l&&l<r&&r<=1&&0<=t&&t<b&&b<=1))return null;
  const {x,y,scale}=crop(box,true);
  if(scale<=1)return null;
  return (src,[w,h],onError)=><svg className="ihb-zoom" aria-hidden="true"
      viewBox={[-x*w/scale,-y*h/scale,w/scale,h/scale].join(' ')} preserveAspectRatio="xMidYMid meet">
    <image href={src} width={w} height={h} onError={onError}/>
    <rect x={l*w} y={t*h} width={(r-l)*w} height={(b-t)*h} vectorEffect="non-scaling-stroke"/>
  </svg>;
}

function HintCard({Frame,frame,time,labels,locked,saved,...rest}){
  const [image,display]=useState('loading');
  const focus=magnifier(frame),zoomed=!locked&&image==='zoomed';
  useEffect(()=>{if(locked)display(value=>value==='zoomed'?'ready':value);},[locked]);
  return <section className="ihb-card" aria-label={time}>
    <div className="ihb-top">
      <time dateTime={frame.at}>{time}</time>
      {frame.label?<span data-label={frame.label}>{labels[frame.label]}</span>:
        focus&&!locked&&(zoomed||image==='ready')?
          <button type="button" aria-pressed={zoomed} onClick={()=>display(zoomed?'ready':'zoomed')}>
            {zoomed?'恢复全图':'放大疑点'}
          </button>:conditions[frame.condition]&&<span>{conditions[frame.condition]}</span>}
    </div>
    {frame.unavailable?<p role="alert">原图记录异常</p>:
      <Frame {...rest} frame={frame} tile locked={locked||!!saved} saved={saved}
        onImageState={display} renderOverlay={focus&&((src,size)=>
          zoomed&&focus(src,size,()=>display('failed')))}/>}
  </section>;
}

export default function HintBoard({endpoint,anchor,requestJSON,requestFile,Photo,Frame,close,stamp,labels,canCheck}){
  const dialog=useRef(null),sequence=useRef(0),writing=useRef(false);
  const marked=useRef(new Set()),resume=useRef(null);
  const [page,show]=useState(null),[busy,wait]=useState(true),[error,warn]=useState('');
  const [retry,retain]=useState(null),[notice,say]=useState('');
  const [edit,change]=useState(null);
  const locked=busy||!!error;
  const frames=page?.frames||[];
  const offerCheck=!!page&&canCheck&&marked.current.size>0;

  async function read(query,decision=null){
    const turn=++sequence.current;
    resume.current={query,decision};
    wait(true);warn('');say('');change(null);retain(null);
    try{
      const data=await requestJSON(endpoint+'/hints/board?'+new URLSearchParams(query),{cache:'no-store'});
      if(turn!==sequence.current)return;
      for(const frame of data.frames){
        if(frame.label==='smoke')marked.current.add(frame.id);
        else marked.current.delete(frame.id);
      }
      show(data);
      if(decision){
        const saved=data.frames.find(f=>f.id===decision.id);
        say(saved?.label!==decision.label?'记录已变化，请核对当前判断':
          decision.restored?'已保存，已恢复原补查规则':'已保存 · '+labels[decision.label]);
      }
    }catch(e){
      if(turn!==sequence.current)return;
      show(null);
      const changed=[401,403,404,409,422].includes(e?.status);
      if(changed){resume.current=null;marked.current.clear();}
      warn(changed?'画面或权限已变化，请重新读取。':
        (decision?'已保存，请重新读取画面。':'暂时无法读取画面。'));
    }finally{if(turn===sequence.current)wait(false);}
  }
  useEffect(()=>{
    const el=dialog.current;
    marked.current.clear();
    el.showModal();
    read({anchor});
    return ()=>{sequence.current++;el.close();};
  },[anchor,endpoint]);

  async function send(payload){
    if(writing.current)return;
    const turn=++sequence.current;
    writing.current=true;
    wait(true);say('');warn('');retain(null);
    try{
      const response=await requestJSON(endpoint,{method:'POST',body:JSON.stringify(payload)});
      if(sequence.current!==turn)return;
      if(!response?.ok)throw Error();
      // Refetch these exact photos, even if new observations joined the inbox.
      await read(frames.map(frame=>['keep',frame.id]),
        {id:payload.frame_id,label:payload.label,restored:response.restored});
    }catch(e){
      if(sequence.current!==turn)return;
      if([401,403,404,409,422].includes(e?.status)){
        resume.current=null;marked.current.clear();
        show(null);warn('记录或权限已变化，请重新读取。');
      }else{
        resume.current={query:frames.map(frame=>['keep',frame.id])};
        retain(payload);warn('保存结果待确认。');
      }
    }finally{
      writing.current=false;
      if(turn===sequence.current)wait(false);
    }
  }
  const submit=fields=>send({version:page.version,request_id:crypto.randomUUID(),...fields});
  const finish=(check=false)=>{if(!writing.current)close(marked.current.size>0,page?.newer||0,check);};
  return <dialog ref={dialog} className="ihb" aria-label="多图核对"
    onCancel={e=>{e.preventDefault();e.stopPropagation();finish();}}>
    <header className={offerCheck?'ihb-with-check':''}>
      <strong>{page?.subject||'多图核对'}</strong>
      {page&&<span>待核对 {page.hints} 张</span>}
      {offerCheck&&<button type="button" className="ia-primary" disabled={locked}
        onClick={()=>finish(true)}>复查当前画面</button>}
      <button type="button" disabled={busy&&!!page} onClick={()=>finish()}>返回单图</button>
    </header>
    {error&&<div className="ihb-error" role="alert">{error}
      {retry&&<button disabled={busy} onClick={()=>send(retry)}>重试保存</button>}
      <button disabled={busy} onClick={()=>read(resume.current?.query||{},resume.current?.decision)}>重新读取</button>
    </div>}
    {page&&!frames.length&&<p>没有待核对的画面</p>}
    {!!frames.length&&<div className="ihb-grid" aria-busy={busy}>
      {frames.map(frame=>{
        const saved=frame.label&&edit!==frame.id;
        return <HintCard key={frame.id} {...{Frame,frame,Photo,labels,locked,requestFile,requestJSON,submit}}
          time={stamp(frame.at)} url={endpoint} saved={saved&&<button type="button" disabled={locked}
            onClick={()=>change(frame.id)}>更正判断</button>}/>;
      })}
    </div>}
    <footer>
      <button disabled={locked||!page?.newer} onClick={()=>read({newer:frames[0].id})}>较新画面</button>
      <small role="status">{busy?'正在处理…':notice||(!error&&frames.length?
        '本组已核对 '+frames.filter(f=>f.label).length+' / '+frames.length:'')}</small>
      <button disabled={locked||!page?.older} onClick={()=>read({older:frames.at(-1).id})}>较早画面</button>
    </footer>
  </dialog>;
}
