// Coordinates are normalized against the original capture, including when panning.
export function viewport(scale,x,y){
  const limit=n=>Math.max(1-scale,Math.min(0,n));
  return {scale,x:limit(x),y:limit(y)};
}

export function cueViewport([left,top,right,bottom]){
  const side=Math.max(right-left,bottom-top);
  const scale=Math.max(1,Math.min(side>.2?2:4,.9/side));
  return viewport(scale,.5-(left+right)*scale/2,.5-(top+bottom)*scale/2);
}
