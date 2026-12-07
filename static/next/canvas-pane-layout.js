/* A bounded IDE split. Small containers stack instead of crushing either pane. */
'use strict';
(function(root){
 const KEY='hlb.canvas.inspector.ratio';
 function dimensions(width,ratio){
  const available=Math.max(0,width-10),stacked=width<760;
  const right=stacked?0:Math.max(300,Math.min(available-380,available*Math.max(.25,Math.min(.65,ratio))));
  return {stacked,right,left:available-right};
 }
 function mount(workspace,splitter,onResize){
  let ratio=.38;try{const stored=localStorage.getItem(KEY);if(stored!==null&&Number.isFinite(Number(stored)))ratio=Math.max(.25,Math.min(.65,Number(stored)));}catch{}
  function apply(){const d=dimensions(workspace.clientWidth,ratio);workspace.classList.toggle('is-stacked',d.stacked);workspace.style.setProperty('--inspector-width',d.right+'px');splitter.setAttribute('aria-valuemin','25');splitter.setAttribute('aria-valuemax','65');splitter.setAttribute('aria-valuenow',String(Math.round(ratio*100)));splitter.setAttribute('aria-valuetext',d.stacked?'窄屏上下排列':'详情占 '+Math.round(d.right/(workspace.clientWidth-10)*100)+'%');onResize();}
  function save(){try{localStorage.setItem(KEY,String(ratio));}catch{}}
  function move(x){const r=workspace.getBoundingClientRect(),d=dimensions(r.width,(r.right-x)/(r.width-10));ratio=d.right/(r.width-10);apply();}
  splitter.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();splitter.setPointerCapture(e.pointerId);document.body.classList.add('resizing-canvas');};
  splitter.onpointermove=e=>{if(splitter.hasPointerCapture(e.pointerId))move(e.clientX);};
  function end(e){if(splitter.hasPointerCapture(e.pointerId))splitter.releasePointerCapture(e.pointerId);document.body.classList.remove('resizing-canvas');save();}
  splitter.onpointerup=end;splitter.onpointercancel=end;splitter.onlostpointercapture=()=>document.body.classList.remove('resizing-canvas');
  splitter.onkeydown=e=>{if(!['ArrowLeft','ArrowRight','Home'].includes(e.key))return;e.preventDefault();ratio=e.key==='Home'?.38:Math.max(.25,Math.min(.65,ratio+(e.key==='ArrowLeft'?.03:-.03)));apply();save();};
  const observer=new ResizeObserver(apply);observer.observe(workspace);apply();
  return {resize:apply,dispose(){observer.disconnect();}};
 }
 root.CanvasPaneLayout={dimensions,mount};
 if(typeof module!=='undefined'&&module.exports)module.exports={dimensions};
})(typeof window!=='undefined'?window:globalThis);
