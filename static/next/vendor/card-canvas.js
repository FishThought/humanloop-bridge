/* Same DAG layout as the archive canvas. All gestures affect view state only. */
'use strict';
(function(root){
 const engine=root.TraceCanvas||(typeof module!=='undefined'?require('./trace-canvas.js'):null);
 function project(cards,edges=null){
  const nodes=[...cards],ids=new Set(nodes.map(n=>n.id));
  const links=edges===null?nodes.slice(1).map((n,i)=>({source:nodes[i].id,target:n.id,relation:'sequence'})):edges;
  return {nodes,edges:links.filter(e=>ids.has(e.source)&&ids.has(e.target)&&e.source!==e.target).map(e=>({...e}))};
 }
 function layout(cards,edges=null){const model=project(cards,edges);return {...engine.layout(model.nodes,model.edges),model};}
 function mount(options){
  const {viewport,world,minimap,renderNode,onSelect,onViewChange=()=>{},reserveRight=()=>0}=options;
  const layoutEngine=options.layout||engine.layout;
  const palette={miniEdge:'#c3b8d0',miniSelected:'#8664ae',miniNode:'#d5c8e3',miniViewport:'#9476b818',miniBorder:'#9578b5',arrow:'#c2bdca',edge:'#c5c0cc',highlight:'#389264',...options.palette};
  viewport.dataset.layoutEngine=options.layout?'FamilyPanorama.lanes':'TraceCanvas.layout';
  const ns='http://www.w3.org/2000/svg';
  const svg=(tag,attrs={})=>{const n=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,String(v));return n;};
  let graph=project([]),base=layout([]),offsets=new Map(),pan={x:0,y:0},scale=1,selected=null,gesture=null,blockClickUntil=0,needFit=true,pending=null,size={w:0,h:0};
  let bounds={x:0,y:0,w:560,h:300};const arrowId='card-canvas-arrow-'+Math.random().toString(36).slice(2);
  function position(id){const p=base.positions.get(id),o=offsets.get(id)||{x:0,y:0};return p?{...p,x:p.x+o.x,y:p.y+o.y}:null;}
  function availableWidth(){return Math.max(160,viewport.clientWidth-reserveRight());}
  function updateBounds(){const p=graph.nodes.map(n=>position(n.id));const x=Math.min(0,...p.map(p=>p.x-35)),y=Math.min(0,...p.map(p=>p.y-45));bounds={x,y,w:Math.max(560,...p.map(p=>p.x+p.w+55))-x,h:Math.max(300,...p.map(p=>p.y+p.h+55))-y};}
  function update(){
   world.style.transform=`translate(${pan.x}px,${pan.y}px) scale(${scale})`;
   viewport.dataset.scale=String(scale);viewport.dataset.panX=String(pan.x);viewport.dataset.panY=String(pan.y);
   if(options.zoomLabel)options.zoomLabel.textContent=Math.round(scale*100)+'%';
   const rect=minimap.querySelector('[data-card-mini-view]');if(rect){rect.setAttribute('x',-pan.x/scale);rect.setAttribute('y',-pan.y/scale);rect.setAttribute('width',availableWidth()/scale);rect.setAttribute('height',viewport.clientHeight/scale);}
  }
  function mini(){
   minimap.replaceChildren();const s=svg('svg',{viewBox:`${bounds.x} ${bounds.y} ${bounds.w} ${bounds.h}`,preserveAspectRatio:'none','aria-hidden':'true'});
   for(const e of graph.edges){const a=position(e.source),b=position(e.target);if(a&&b)s.append(svg('path',{d:`M${a.x+a.w} ${a.y+a.h/2} L${b.x} ${b.y+b.h/2}`,stroke:palette.miniEdge,'stroke-width':3,fill:'none'}));}
   for(const n of graph.nodes){const p=position(n.id);s.append(svg('rect',{x:p.x,y:p.y,width:p.w,height:p.h,rx:10,fill:n.id===selected?palette.miniSelected:palette.miniNode}));}
   s.append(svg('rect',{'data-card-mini-view':'',fill:palette.miniViewport,stroke:palette.miniBorder,'stroke-width':3}));minimap.append(s);update();
  }
  function edges(){
   world.querySelector('.card-canvas-edges')?.remove();
   const lines=svg('svg',{class:'card-canvas-edges card-flow-lines',width:Math.max(1,bounds.x+bounds.w),height:Math.max(1,bounds.y+bounds.h),'aria-hidden':'true'});
   const defs=svg('defs'),marker=svg('marker',{id:arrowId,markerWidth:7,markerHeight:7,refX:6,refY:3,orient:'auto'});marker.append(svg('path',{d:'M0 0 L6 3 L0 6',fill:palette.arrow}));defs.append(marker);lines.append(defs);
   for(const e of graph.edges){const a=position(e.source),b=position(e.target);if(!a||!b)continue;const x=a.x+a.w,y=a.y+a.h/2,tx=b.x,ty=b.y+b.h/2,bend=Math.max(35,Math.abs(tx-x)/2);
    const attrs={d:`M${x} ${y} C${x+bend} ${y},${tx-bend} ${ty},${tx} ${ty}`,fill:'none',stroke:e.highlight?palette.highlight:palette.edge,'stroke-width':e.highlight?3:1.7,'marker-end':`url(#${arrowId})`,'data-card-edge':'','data-relation':e.relation||'sequence'};
    if(e.dashed===true||e.relation==='fork'&&e.dashed!==false)attrs['stroke-dasharray']='6 5';lines.append(svg('path',attrs));
    if(options.edgeLabels&&e.label){const text=svg('text',{x:(x+tx)/2,y:(y+ty)/2-8,fill:palette.edge,'font-size':11,'text-anchor':'middle'});text.textContent=String(e.label).slice(0,32);const title=svg('title');title.textContent=e.label;text.append(title);lines.append(text);}}
   world.prepend(lines);
  }
  function syncSelection(){for(const n of world.querySelectorAll('[data-card-id]')){n.classList.toggle('selected',n.dataset.cardId===selected);n.querySelector('.canvas-node-select')?.setAttribute('aria-pressed',String(n.dataset.cardId===selected));}mini();}
  function draw(){
   world.replaceChildren();updateBounds();world.style.width=(bounds.x+bounds.w)+'px';world.style.height=(bounds.y+bounds.h)+'px';
   for(const n of graph.nodes){const p=position(n.id),card=renderNode(n,p);card.dataset.cardId=n.id;card.style.left=p.x+'px';card.style.top=p.y+'px';card.style.width=p.w+'px';card.style.height=p.h+'px';
    const b=card.querySelector('.canvas-node-select');if(b){b.onclick=()=>{if(Date.now()>=blockClickUntil)onSelect(n.id);};b.onkeydown=event=>{if(!['ArrowLeft','ArrowRight'].includes(event.key))return;event.preventDefault();const i=graph.nodes.indexOf(n)+(event.key==='ArrowRight'?1:-1);if(graph.nodes[i]){onSelect(graph.nodes[i].id);world.querySelector(`[data-card-id="${graph.nodes[i].id}"] .canvas-node-select`)?.focus();}};}
    world.append(card);}
   edges();syncSelection();update();
  }
  function setGraph(cards,links=null,selection=null){
   if(gesture){pending={cards,links,selection};return;}
   graph=project(cards,links);base=layoutEngine(graph.nodes,graph.edges);selected=selection;
   for(const id of offsets.keys())if(!base.positions.has(id))offsets.delete(id);
   draw();if(needFit&&graph.nodes.length&&viewport.clientWidth){needFit=false;fit();}
  }
  function resize(){
   if(!viewport.clientWidth||!viewport.clientHeight){update();return;}
   const next={w:availableWidth(),h:viewport.clientHeight};
   if(needFit&&graph.nodes.length){needFit=false;fit();return;}
   if(size.w&&size.h){pan.x+=(next.w-size.w)/2;pan.y+=(next.h-size.h)/2;}
   size=next;update();
  }
  function zoom(value,point=null){const next=Math.max(.04,Math.min(2.5,value)),p=point||{x:availableWidth()/2,y:viewport.clientHeight/2},ratio=next/scale;pan={x:p.x-(p.x-pan.x)*ratio,y:p.y-(p.y-pan.y)*ratio};scale=next;size={w:availableWidth(),h:viewport.clientHeight};update();onViewChange();}
  function fit(){if(!viewport.clientWidth||!graph.nodes.length)return;updateBounds();scale=Math.max(.04,Math.min(1.1,(availableWidth()-60)/bounds.w,(viewport.clientHeight-90)/bounds.h));pan={x:(availableWidth()-bounds.w*scale)/2-bounds.x*scale,y:(viewport.clientHeight-bounds.h*scale)/2-bounds.y*scale};size={w:availableWidth(),h:viewport.clientHeight};update();onViewChange();}
  function focus(id,force=false){const p=position(id);if(!p||!viewport.clientWidth)return;const left=p.x*scale+pan.x,top=p.y*scale+pan.y,w=availableWidth(),h=viewport.clientHeight;
   if(!force&&left>=25&&top>=50&&left+p.w*scale<=w-25&&top+p.h*scale<=h-85)return;
   if(force)scale=Math.max(.7,scale);pan={x:w/2-(p.x+p.w/2)*scale,y:h/2-(p.y+p.h/2)*scale};size={w:availableWidth(),h:viewport.clientHeight};update();onViewChange();}
  function reset(){offsets.clear();draw();fit();}
  function state(){return {scale,pan:{...pan},size:{...size},offsets:[...offsets].map(([id,p])=>[id,{...p}])};}
  function restore(s){if(!s){offsets.clear();pan={x:0,y:0};scale=1;size={w:0,h:0};needFit=true;return;}
   scale=Number.isFinite(s.scale)?Math.max(.04,Math.min(2.5,s.scale)):1;pan=Number.isFinite(s.pan?.x)&&Number.isFinite(s.pan?.y)?{...s.pan}:{x:0,y:0};offsets=new Map((s.offsets||[]).filter(([,p])=>Number.isFinite(p.x)&&Number.isFinite(p.y)));needFit=false;size=s.size&&Number.isFinite(s.size.w)&&Number.isFinite(s.size.h)?{...s.size}:{w:0,h:0};update();}
  viewport.addEventListener('selectstart',event=>event.preventDefault());
  viewport.addEventListener('pointerdown',event=>{if(event.button!==0||event.target.closest('.card-canvas-navigation,.node-command-bar,.branch-node-actions'))return;const node=event.target.closest('[data-card-id]');gesture={id:event.pointerId,x:event.clientX,y:event.clientY,pan:{...pan},nodeId:node?.dataset.cardId,offset:{...(offsets.get(node?.dataset.cardId)||{x:0,y:0})},moved:false};});
  viewport.addEventListener('pointermove',event=>{if(!gesture||event.pointerId!==gesture.id)return;const dx=event.clientX-gesture.x,dy=event.clientY-gesture.y;if(!gesture.moved&&Math.hypot(dx,dy)<4)return;if(!gesture.moved){options.onInteraction?.('pan');gesture.moved=true;viewport.setPointerCapture(event.pointerId);viewport.classList.add('dragging');document.body.classList.add('card-canvas-dragging');window.getSelection?.()?.removeAllRanges?.();}
   if(gesture.nodeId){offsets.set(gesture.nodeId,{x:gesture.offset.x+dx/scale,y:gesture.offset.y+dy/scale});const p=position(gesture.nodeId),card=world.querySelector(`[data-card-id="${gesture.nodeId}"]`);if(card){card.style.left=p.x+'px';card.style.top=p.y+'px';}updateBounds();edges();mini();}
   else pan={x:gesture.pan.x+dx,y:gesture.pan.y+dy};update();});
  function end(event){if(!gesture||event.pointerId!==gesture.id)return;const moved=gesture.moved;gesture=null;viewport.classList.remove('dragging');document.body.classList.remove('card-canvas-dragging');if(viewport.hasPointerCapture(event.pointerId))viewport.releasePointerCapture(event.pointerId);if(moved){blockClickUntil=Date.now()+200;onViewChange();}if(pending){const p=pending;pending=null;setGraph(p.cards,p.links,p.selection);}}
  viewport.addEventListener('pointerup',end);viewport.addEventListener('pointercancel',end);
  viewport.addEventListener('wheel',event=>{if(event.target.closest('.card-canvas-navigation'))return;options.onInteraction?.('zoom');event.preventDefault();const r=viewport.getBoundingClientRect();if(event.shiftKey){pan.x-=event.deltaY;pan.y-=event.deltaX;update();onViewChange();}else zoom(scale*Math.exp(-event.deltaY*.0015),{x:event.clientX-r.left,y:event.clientY-r.top});},{passive:false});
  viewport.addEventListener('keydown',event=>{if(event.target!==viewport)return;const d={ArrowLeft:[40,0],ArrowRight:[-40,0],ArrowUp:[0,40],ArrowDown:[0,-40]}[event.key];if(d){event.preventDefault();pan.x+=d[0];pan.y+=d[1];update();onViewChange();}else if(event.key==='+'||event.key==='='){event.preventDefault();zoom(scale*1.2);}else if(event.key==='-'){event.preventDefault();zoom(scale/1.2);}});
  minimap.addEventListener('click',event=>{const r=minimap.getBoundingClientRect(),x=bounds.x+(event.clientX-r.left)/r.width*bounds.w,y=bounds.y+(event.clientY-r.top)/r.height*bounds.h;pan={x:availableWidth()/2-x*scale,y:viewport.clientHeight/2-y*scale};update();onViewChange();});
  const observer=new ResizeObserver(resize);observer.observe(viewport);
  return {setGraph,select(id){selected=id;syncSelection();},zoom,fit,focus,reset,state,restore,resize};
 }
 const api={project,layout,mount};root.CardCanvas=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
})(typeof window!=='undefined'?window:globalThis);
