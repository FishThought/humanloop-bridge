/* Preview adapter: original UI and backend contracts remain unchanged. */
(() => {
 'use strict';
 const $=id=>document.getElementById(id), api=BridgeAPI.request;
 const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=String(text);if(cls)n.className=cls;return n;};
 function shortTitle(text,max=22){const s=String(text||'').replace(/\s+/g,' ').trim();if(s.length<=max)return s;const cut=s.split(/[。！？；\n]/)[0].trim();if(cut.length>=6&&cut.length<=max)return cut;return s.slice(0,max-1).trimEnd()+'…';}
 let sid=new URLSearchParams(location.search).get('session'),session={},cards=[],events=[],family={},nodes=[],selected=null,demo=false,busy=false,generation=0,readOnlyView=false; const drafts=new Map();let canvasSessionKey=null,lastGraphSig='',lastDetailSig='';
 let navView='canvas',boardMode=localStorage.getItem('hlb.board.mode')==='matrix'?'matrix':'canvas';
 function switchView(view){
  navView=view;
  document.querySelectorAll('[data-view]').forEach(x=>{const active=x.dataset.view===view;x.classList.toggle('active',active);x.setAttribute('aria-selected',String(active));});
  syncBoardVisibility();
 }
 function syncBoardVisibility(){
  const hasWorkflow=!!session.workflow;
  $('canvas-workbench').hidden=home||(navView!=='canvas'&&navView!=='family');
  traceDetails.setVisible(!home&&navView==='trace');
  if($('board-title'))$('board-title').textContent=navView==='trace'?'行为轨迹':navView==='family'?'分支谱系':boardMode==='matrix'&&hasWorkflow?'步骤与打卡矩阵':'卡片节点画布';
  const sw=$('board-view-switch');
  if(sw){
   sw.hidden=!hasWorkflow||navView!=='canvas';
   sw.querySelectorAll('[data-board-mode]').forEach(b=>{const active=b.dataset.boardMode===boardMode;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));});
  }
  const showCanvas=navView==='canvas'&&(!hasWorkflow||boardMode==='canvas');
  const showMatrix=navView==='canvas'&&hasWorkflow&&boardMode==='matrix';
  $('viewport').hidden=!showCanvas;
  const tb=$('card-canvas-toolbar');if(tb)tb.hidden=!showCanvas;
  workflowBoard.setMatrixVisible(showMatrix);
  $('trace').hidden=navView!=='trace';
  $('family').hidden=navView!=='family';
  $('fit').disabled=!showCanvas;
  if(showCanvas){canvas.resize();if(selected)canvas.select(selected);}
 }
 function toast(t){$('toast').textContent=t;$('toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').hidden=true,4500);}
 let home=true,selectedHostExternal=null,taskPages=1;
 function showHome(value){home=value;$('title').textContent=value?'概览':session.title||'路线工作台';const crumb=$('topbar-crumb');if(crumb)crumb.textContent=value?'概览':session.title||session.session_id||'路线工作台';document.body.classList.toggle('is-home',value);syncBoardVisibility();if(!value)canvas.resize();syncTopbarActions();}
 function syncTopbarActions(){
  const hasSession=!home&&!demo&&!!sid;
  const isTask=hasSession&&!!session.task_id;
  const owned=isTask&&session.control&&(session.control.host.active_task_id||session.control.host.pending_task_id)===session.task_id;
  const retryBtn=$('topbar-retry');
  if(retryBtn){
   retryBtn.disabled=!hasSession;
   retryBtn.textContent=isTask&&session.lifecycle==='draft'?'启动任务 ↻':isTask&&session.lifecycle==='suspended'?'恢复观测 ↻':'重放 / 失败重试 ↻';
  }
  const branchBtn=$('topbar-branch');
  if(branchBtn){branchBtn.disabled=!hasSession||!cards.length;}
  const folderBtn=$('topbar-folder');
  if(folderBtn){folderBtn.disabled=!hasSession;}
  const exportBtn=$('topbar-export');
  if(exportBtn){exportBtn.disabled=!hasSession;}
  const delBtn=$('topbar-delete');
  if(delBtn){delBtn.disabled=!isTask;}
  const stopBtn=$('topbar-stop');
  if(stopBtn){
   const canStop=isTask&&((owned&&session.control?.mode!=='closing')||(session.lifecycle==='draft'&&!owned));
   stopBtn.disabled=!canStop;
   stopBtn.textContent=isTask&&session.lifecycle==='draft'&&!owned?'取消草稿':'停止观测';
  }
 }
 const attach=AttachDialog.mount(api,async(meta)=>{if(!meta.task_id&&meta.host_key){selectedHostExternal=meta.external_session_id;showHome(true);await refresh();return;}generation++;sid=meta.session_id;session=meta;cards=[];events=[];family={};readOnlyView=false;selected=null;lastGraphSig='';lastDetailSig='';showHome(false);render();await refresh();},toast);
 const toggle=$('toggle-sidebar');
 function collapse(value){document.body.classList.toggle('sidebar-collapsed',value);toggle.textContent=value?'☰ 显示侧栏':'☰ 隐藏侧栏';toggle.setAttribute('aria-expanded',String(!value));localStorage.setItem('hlb.sidebar.collapsed',String(value));if(typeof canvas!=='undefined')canvas.resize();}
 toggle.onclick=()=>collapse(!document.body.classList.contains('sidebar-collapsed'));
 $('home-link').onclick=event=>{event.preventDefault();showHome(true);};$('home-button').onclick=()=>showHome(true);
 $('home-observed').onclick=()=>showHome(false);$('home-demo').onclick=()=>$('demo').click();
 const sidebar=SessionSidebar.mount($('sessions'),{
 notify:toast,
 loadMoreTasks(){taskPages++;refresh();},
 options(s){openOptions(s);},
 select(id,view,opts){showHome(false);readOnlyView=!!opts?.readOnly;if(!demo){generation++;sid=id;selected=null;lastGraphSig='';lastDetailSig='';canvas.restore(null);refresh();}},
 create(intent='session',defaultExternalId=null){attach.open(intent,defaultExternalId||selectedHostExternal);},
 async openHostSession(externalSessionId,title){if(demo)return;try{const r=await api('/api/dsh/attach',{external_session_id:externalSessionId});selectedHostExternal=externalSessionId;toast('宿主已收录，未创建任务。需要观测时点新建任务。');showHome(true);}catch(e){toast('接入失败：'+e.message);}}

 });
 const canvas=CardCanvas.mount({viewport:$('viewport'),world:$('world'),minimap:$('minimap'),zoomLabel:$('zoom'),layout:RouteMatrixLayout.layout,onSelect:id=>select(id,false,true),renderNode:n=>HumanLoopNode.render(n,{select:()=>select(n.id,false,true),focus:()=>canvas.focus(n.id,true),trace:()=>{select(n.id,false,true);switchView('trace');},branch:()=>{select(n.id,false,true);const b=$('detail').querySelector('.inspector-branch-btn');if(b)b.click();else toast('此节点没有可恢复的存档');}})});
 const traceDetails=SessionTrace.mount(api,toast);
 const workflowBoard=WorkflowBoard.mount(api,toast,refresh,id=>{switchView('canvas');select(id,false,true);});
 const taskControls=TaskControls.mount(api,toast,refresh,id=>attach.open('resume',null,id),()=>openPendingReview());
// 审批入口不再切到独立视图：选中待审批节点（或当前焦点节点），详情直接落在「指导与复核」分区。
function focusGuidanceTab(){
 const bar=$('detail').querySelector('.node-inspector-tabs');
 if(bar&&bar.children[2])bar.children[2].click();
}
function openPendingReview(){
 const pending=workflowBoard.pendingCard();
 if(!pending){toast('当前没有待审批的主计划或打卡批次');return;}
 const target=nodes.find(n=>n.card?.card_id===pending)||nodes.find(n=>n.active)||nodes.find(n=>n.card)||nodes[0];
 switchView('canvas');
 if(!target){toast(`待审批：${pending} · 等待模型提交节点后可在「指导与复核」分区处理`);return;}
 select(target.id,false,true);
 focusGuidanceTab();
 if(!nodes.some(n=>n.card?.card_id===pending))toast(`待审批：${pending} 属于主计划版本，已在「指导与复核」分区展开`);
}
 $('enable-workflow').onclick=async()=>{if(!sid||demo){toast('请先选择真实调试会话');return;}const value=await UIForms.text('启用滑动窗口主计划','每窗口最多步骤数（1—20）','5',v=>Number.isInteger(Number(v))&&Number(v)>=1&&Number(v)<=20?'':'请输入1—20');if(value===null)return;await workflowBoard.enable(sid,Number(value));};
 // CardCanvas stays upstream-identical; vertical edges for step -> checkpoint progress are corrected here.
 function verticalEdges(){
  const progressLinks=links.filter(l=>l.relation==='progress');
  let idx=0;
  for(const path of $('world').querySelectorAll('[data-card-edge]')){
   if(path.dataset.relation!=='progress')continue;
   const e=progressLinks[idx++];if(!e)continue;
   const a=$('world').querySelector(`[data-card-id="${e.source}"]`),b=$('world').querySelector(`[data-card-id="${e.target}"]`);
   if(a&&b){
    const aw=parseFloat(a.style.width)||278,ah=parseFloat(a.style.height)||112,bw=parseFloat(b.style.width)||278;
    const x=parseFloat(a.style.left)+aw/2,y=parseFloat(a.style.top)+ah,tx=parseFloat(b.style.left)+bw/2,ty=parseFloat(b.style.top);
    const dy=Math.max(18,Math.abs(ty-y)/2);
    path.setAttribute('d',`M${x} ${y} C${x} ${y+dy},${tx} ${ty-dy},${tx} ${ty}`);
   }
  }
 }
 const clock=NumberFlowClock.mount($('elapsed-clock'));
 let bpCollapsed=false;
 function formatClockOfDay(iso){if(!iso)return '';const d=new Date(iso);if(Number.isNaN(d.getTime()))return '';return d.toLocaleTimeString('zh-CN',{hour12:false});}
 function updateClock(){
  const dot=$('live-pulse-dot');
  if(!session||!session.created_at){clock.setEmpty();if(dot)dot.className='live-pulse-dot is-idle';return;}
  const startMs=Date.parse(session.created_at);
  if(Number.isNaN(startMs)){clock.setEmpty();if(dot)dot.className='live-pulse-dot is-idle';return;}
  const bp=session.breakpoint||{};
  const wfPhase=session.workflow?.phase;
  const isRunning=wfPhase?wfPhase==='running':(bp.status==='running'||!bp.status);
  const endMs=isRunning?Date.now():(Date.parse(session.updated_at||'')||Date.now());
  const secs=Math.max(0,Math.floor((endMs-startMs)/1000));
  clock.setSeconds(secs);
  clock.setState(isRunning?'running':'paused');
  if(dot)dot.className='live-pulse-dot '+(isRunning?'is-running':'is-paused');
 }
 function renderBreakpointPanel(){
  const panel=$('card-breakpoint-panel');if(!panel)return;
  if(session.task_id){panel.hidden=true;return;}
  const pending=cards.find(c=>c.decision?.status==='pending');
  if(!pending||home){panel.hidden=true;return;}
  panel.hidden=false;
  $('card-breakpoint-status').textContent='等待审核';
  $('card-breakpoint-id').textContent=(pending.card_id||'')+(pending.route_id?' · '+pending.route_id:'');
  const content=$('card-breakpoint-content');
  content.hidden=bpCollapsed;
  $('card-breakpoint-toggle').textContent=bpCollapsed?'展开':'收起';
  $('card-breakpoint-card').textContent=[pending.title,pending.claimed_outcome?'声明：'+pending.claimed_outcome:'',pending.problem?'当前问题：'+pending.problem:''].filter(Boolean).join('\n\n')||'未提供卡片声明';
  $('card-breakpoint-plan').textContent=pending.plan||'模型未提供下一步计划';
  const ev=pending.objective_evidence||{};
  $('card-breakpoint-evidence').textContent=`客观记录：工具 ${ev.tools?.total??'未知'} 次 · 报错 ${ev.tools?.error_count??'未知'} 次`;
  const flagsBox=$('card-breakpoint-flags');flagsBox.replaceChildren();
  for(const f of ev.discrepancy_flags||[]){const box=el('div',f.message,'flag');box.append(el('small',(f.source_event_ids||[]).join(' / ')));flagsBox.append(box);}
  const patches=ev.workspace_diff?.patches||[];
  const diffBox=$('card-breakpoint-diff-box'),diffWrap=$('card-breakpoint-diff');
  diffWrap.replaceChildren();diffBox.hidden=!patches.length;
  for(const p of patches){const det=el('details');det.append(el('summary',p.path+' · '+p.change),el('pre',p.diff||(p.binary?'二进制文件':'无文本差异')));diffWrap.append(det);}
  $('card-breakpoint-raw').textContent=JSON.stringify(pending,null,2);
  const input=$('card-breakpoint-input');
  const key=sid+':'+pending.card_id;
  if(document.activeElement!==input)input.value=drafts.get(key)||'';
  input.oninput=()=>drafts.set(key,input.value);
  const decide=action=>mutate(`/api/sessions/${encodeURIComponent(sid)}/checkpoints/${encodeURIComponent(pending.card_id)}/decide`,{action,guidance:input.value});
  $('card-breakpoint-release').disabled=demo;$('card-breakpoint-release').onclick=()=>decide('continue');
  $('card-breakpoint-guide').disabled=demo;$('card-breakpoint-guide').onclick=()=>decide('guide');
  $('card-breakpoint-abort').disabled=demo;$('card-breakpoint-abort').onclick=async()=>{const ok=await UIForms.confirm({title:'终止当前断点执行',badge:pending.card_id,tone:'danger',message:'确定向 Agent 返回终止决策吗？',detail:'当前批次将标记为终止，已产生的历史记录仍会保留。',confirmText:'确认终止',cancelText:'取消'});if(ok)decide('abort');};
  $('card-breakpoint-branch').disabled=demo;$('card-breakpoint-branch').onclick=async()=>{const ok=await UIForms.confirm({title:'从当前断点另开分支',badge:pending.card_id,message:'将基于当前存档创建独立分支工作区，并在新分支中继续探索。',detail:'原工作区与历史记录将完整保留，不会相互覆盖。',confirmText:'创建分支',cancelText:'取消'});if(!ok)return;try{const r=await api(`/api/sessions/${encodeURIComponent(sid)}/cards/${encodeURIComponent(pending.card_id)}/branch`,{strategy:'copy',guidance:input.value});toast('已创建 '+r.session_id);await refresh();}catch(e){toast(e.message);}};
 }
 $('card-breakpoint-toggle').onclick=()=>{bpCollapsed=!bpCollapsed;$('card-breakpoint-content').hidden=bpCollapsed;$('card-breakpoint-toggle').textContent=bpCollapsed?'展开':'收起';};
 let links=[];
 function render(){
  $('title').textContent=home?'概览':session.title||'路线工作台';const crumb=$('topbar-crumb');if(crumb)crumb.textContent=home?'概览':session.title||session.session_id||'路线工作台';const bp=session.breakpoint||{};
  $('session-mode').textContent=demo?'离线演示 · DEMO PREVIEW':`真实会话 · ${(session.agent_kind||'DSH').toUpperCase()} BRIDGE`;
  $('workspace-path').textContent=session.workspace_dir||session.external_session_id||'尚未绑定工作区';
  let statusText=({running:'执行中',paused:'等待人工决定',must_checkpoint:'等待阶段打卡'})[bp.status]||'未开始';
  if(session.workflow)statusText=({awaiting_plan:'等待规划',awaiting_review:'等待审批',revising:'修订中（执行锁定）',checkpoint_required:'等待打卡',running:'执行中',stopped:'已终止'})[session.workflow.phase]||session.workflow.phase;
  if(session.lifecycle==='draft')statusText='尚未启动';if(session.lifecycle==='suspended')statusText='已挂起';if(session.lifecycle==='completed')statusText='已完成';if(session.lifecycle==='stopped')statusText='已退出观测';if(session.control?.mode==='pending')statusText='等待宿主接入';if(session.control?.mode==='closing')statusText='正在退出观测';
  const isRunning=session.lifecycle&&session.lifecycle!=='open'?false:session.workflow?session.workflow.phase==='running':bp.status==='running';
  const isPaused=session.workflow?['awaiting_review','checkpoint_required','revising'].includes(session.workflow.phase):['paused','must_checkpoint'].includes(bp.status);
  const isReadOnly=readOnlyView||(!!session.session_id&&SessionSidebar.classifyTask(session).readOnly);
  const badge=$('state-badge');badge.textContent=isReadOnly?`${statusText} · 只读`:statusText;badge.className='state-badge'+(isReadOnly?'':isRunning?' is-running':isPaused?' is-paused':'');
  const phasePill=$('live-phase-pill');phasePill.textContent=isReadOnly?'历史只读':statusText;phasePill.className='live-meta-pill is-phase'+(isPaused&&!isReadOnly?' is-paused':'');
  const modeLabels={card:'卡片断点',off:'自动放行',auto_step:'自动步数刹车'};
  $('live-budget-pill').textContent=modeLabels[bp.mode]||'不限时';
  $('count').textContent=cards.length;$('ops').textContent=bp.ops_since_card??'—';$('reads').textContent=bp.readonly_ops_since_card??'—';$('pause').disabled=demo||!sid||isReadOnly||!!(session.task_id&&session.control?.mode!=='active');
  const ew=$('enable-workflow');if(ew)ew.disabled=demo||!sid||isReadOnly||!!(session.task_id&&session.control?.mode!=='active');
  const pendingCard=cards.find(c=>c.decision?.status==='pending');
  $('drift-status-summary').textContent=isReadOnly?'历史观测（只读查看）：不会激活或打断当前正在运行的其他任务':pendingCard?`卡片断点待审核：${pendingCard.card_id} · ${pendingCard.title}`:`卡片回填观测：${statusText} · 本轮写入/执行 ${bp.ops_since_card??0} · 只读 ${bp.readonly_ops_since_card??0}`;
  const autoBtn=$('card-breakpoint-auto'),autoOn=bp.mode==='off';
  autoBtn.setAttribute('aria-checked',String(autoOn));autoBtn.disabled=demo||!sid||isReadOnly||!!(session.task_id&&session.control?.mode!=='active');
  $('card-breakpoint-auto-state').textContent=autoOn?'开':'关';
  const started=formatClockOfDay(session.created_at);
  $('experiment-live-note').textContent=isReadOnly?`历史观测 · 默认只读查看${started?' · 始于 '+started:''}；可浏览节点与轨迹，不会误激活覆盖运行中任务。`:`计时含准备与人工等待${started?' · 始于 '+started:''}；点击卡片节点可快速定位详情或从此存档另开分支。`;
  $('notice').textContent=session.workflow?'模型自报主计划 · 可在右上角切换节点画布 / 矩阵视图':demo?'演示模式 · 所有示例均为虚构数据 · 不会写入后端':'只展示关键节点与路线，不铺开工具流水账';
  updateClock();renderBreakpointPanel();traceDetails.update(session,events,cards,family);
  const routes=Array.isArray(session.routes)?session.routes.slice():[];
  if(session.task_id&&!session.workflow?.plans?.length)routes.length=0;
  const routeIds=new Set(routes.map(r=>r.route_id));
  if(cards.some(c=>!routeIds.has(c.route_id)))routes.unshift({route_id:'R0',title:'探索 / 未归属',goal:'当前协议尚无阶段规划，历史卡片保留在此。'});
  nodes=[];links=[];
  for(const r of routes){const rid=r.route_id,header='route-'+rid;nodes.push({id:header,route:rid,kind:'route',label:rid+' / 阶段',title:r.title||r.goal||rid,caption:r.status||'未设置状态',raw:r});let prev=header;
   for(const c of cards.filter(c=>(routeIds.has(c.route_id)?c.route_id:'R0')===rid)){const id='card-'+c.card_id,flags=c.objective_evidence?.discrepancy_flags||[];nodes.push({id,route:rid,kind:'checkpoint',label:c.card_id+' / 存档',title:c.title,caption:(c.decision?.status==='pending'?'待审批':'已记录')+' · '+(flags.length?flags.length+' 项待核查':'验收状态待核对'),card:c});links.push({source:prev,target:id,relation:'progress'});prev=id;
    if(c.decision?.guidance){const gid='guide-'+c.card_id;nodes.push({id:gid,route:rid,kind:'guidance',label:'人工指导 / 已记录',title:c.decision.guidance,caption:c.decision.action,raw:c.decision});links.push({source:prev,target:gid,relation:'progress'});prev=gid;}}
   if(events.some(e=>e.type==='hook_post')&&rid===(routes.find(r=>r.status==='active')?.route_id||routes[0].route_id)){const recent=events.filter(e=>e.type==='hook_post').slice(-1)[0];nodes.push({id:'live',route:rid,kind:'live',label:'当前区间 / 实时汇总',title:recent?.payload?.tool_name||'等待工具记录',caption:`写/执行 ${bp.ops_since_card??0} · 只读 ${bp.readonly_ops_since_card??0} · 连错 ${bp.consecutive_errors??0}`,raw:bp});links.push({source:prev,target:'live',relation:'progress'});}}
  routes.slice(1).forEach((r,i)=>links.push({source:'route-'+routes[i].route_id,target:'route-'+r.route_id,relation:'stage'}));
  if(session.task_id){
   nodes=[];links=[];
   const w=session.workflow,plan=w?.plans?.find(p=>p.revision===w.revision);
   if(plan){
    const winBatches=w.batches.filter(b=>b.window===plan.window);
    for(const step of plan.steps){
     const header='step-'+step.step_id;
     const stepStatus=w.steps.find(x=>x.step_id===step.step_id)?.status||step.status||'pending';
     const stepBatches=winBatches.filter(b=>b.updates.some(u=>u.step_id===step.step_id));
     const isActive=Array.isArray(w.active_step_ids)&&w.active_step_ids.includes(step.step_id);
     nodes.push({id:header,route:step.step_id,kind:'route',badge:step.step_id,label:step.step_id+' / v'+plan.revision,title:shortTitle(step.title,24),fullTitle:step.title,caption:stepStatus,stepStatus,summary:step.done_when||'',planRevision:plan.revision,footerLeft:`规划 v${plan.revision} · 窗口 ${plan.window}`,batchCount:stepBatches.length,active:isActive,step,batches:stepBatches,raw:step});
     let prev=header,stepRow=0;
     for(const batch of winBatches){
      const update=batch.updates.find(u=>u.step_id===step.step_id);if(!update)continue;
      stepRow++;
      const card=cards.find(c=>c.card_id===batch.checkpoint_id),id='batch-'+batch.checkpoint_id+'-'+step.step_id;
      const singleStepBatch=batch.updates.length===1;
      const rawTitle=(update.title||'').trim()||(singleStepBatch&&card?.title&&card.title.length<=28?card.title:'')||shortTitle(update.summary,22);
      nodes.push({id,row:stepRow,route:step.step_id,kind:'checkpoint',badge:batch.checkpoint_id,label:batch.checkpoint_id+' / '+step.step_id,title:rawTitle,fullTitle:update.title||update.summary||(singleStepBatch?card?.title:''),caption:update.status,updateStatus:update.status,card,raw:update});
      links.push({source:prev,target:id,relation:'progress'});prev=id;
     }
    }
    plan.steps.slice(1).forEach((s,i)=>links.push({source:'step-'+plan.steps[i].step_id,target:'step-'+s.step_id,relation:'stage'}));
   }
  }
  if(!nodes.some(n=>n.id===selected))selected=nodes.find(n=>n.card?.decision?.status==='pending')?.id||nodes[0]?.id||null;
  let empty=$('task-empty-state');if(!empty){empty=el('div',undefined,'task-empty-state');empty.id='task-empty-state';$('viewport').append(empty);}
  empty.hidden=nodes.length>0;empty.textContent=session.lifecycle==='draft'?'尚未启动 · 点击右侧「启动任务」后，dsh 会收到你的任务目标':'等待模型提交第 1 版主计划，尚无真实节点';
  if(!nodes.length){lastDetailSig='';$('ins-title').textContent='暂无真实节点';$('detail').replaceChildren(el('p','模型提交主计划或检查点后，详情将在这里显示。'));}
  const cnt=$('canvas-count');if(cnt)cnt.textContent=`${nodes.length} 个关键节点 · 跟随最新`;
  const mbc=$('manual-breakpoint-canvas');if(mbc)mbc.disabled=$('pause').disabled;
  const sessionKey=String(demo)+String(sid);
  const graphSig=JSON.stringify([sessionKey,nodes.map(n=>({id:n.id,row:n.row,route:n.route,kind:n.kind,badge:n.badge,title:n.title,caption:n.caption,stepStatus:n.stepStatus,updateStatus:n.updateStatus,summary:n.summary,footerLeft:n.footerLeft,batchCount:n.batchCount,active:n.active,cardId:n.card?.card_id,cardStatus:n.card?.decision?.status,cardGuide:n.card?.decision?.guidance,tools:n.card?.objective_evidence?.tools})),links]);
  if(graphSig!==lastGraphSig||canvasSessionKey!==sessionKey){
   lastGraphSig=graphSig;
   canvas.setGraph(nodes,links,selected);
   if(canvasSessionKey!==sessionKey){canvasSessionKey=sessionKey;canvas.zoom(.85);if(selected)canvas.focus(selected,true);}
   verticalEdges();
  }else{
   canvas.select(selected);
  }
  const activeNode=nodes.find(n=>n.id===selected);
  const detailSig=activeNode?JSON.stringify([selected,activeNode.stepStatus,activeNode.updateStatus,activeNode.batchCount,activeNode.card?.decision,activeNode.raw]):'';
  workflowBoard.render(session);
  if(activeNode&&detailSig!==lastDetailSig){lastDetailSig=detailSig;select(selected,true);}taskControls.render(session);syncBoardVisibility();syncTopbarActions();applyCanvasSearch();
  $('trace').replaceChildren(...events.slice().reverse().map(e=>{const d=el('div',undefined,'event');d.append(el('small',e.event_id+' · '+e.type),el('pre',JSON.stringify(e.payload,null,2)));return d;}));
  $('family').replaceChildren(...(family.nodes||[]).map(n=>{const d=el('div',undefined,'event');d.append(el('b',n.title||n.session_id),el('p',n.session_id),el('small',n.parent_session_id?'源自 '+n.parent_session_id+' @ '+n.parent_checkpoint_id:'根会话'));return d;}));
 }
 function select(id,fromRender=false,revealInspector=false){
  if(typeof id==='string'&&id.startsWith('card-')&&!nodes.some(n=>n.id===id))id=nodes.find(n=>n.card?.card_id===id.slice(5))?.id||id;
  selected=id;canvas.select(id);
  if(revealInspector){$('workspace').classList.remove('is-inspector-hidden');canvas.resize();}
  const n=nodes.find(n=>n.id===id);if(!n)return;
  if(!fromRender)lastDetailSig=JSON.stringify([selected,n.stepStatus,n.updateStatus,n.batchCount,n.card?.decision,n.raw]);
  $('ins-title').textContent=n.title;
  $('ins-title').title=n.fullTitle||n.title||'';
  const d=$('detail');d.replaceChildren();
  const block=(title,text)=>{if(!text)return;const box=el('div',undefined,'inspector-block');box.append(el('h4',title),el('p',text));d.append(box);};
  const metaRow=el('div',undefined,'inspector-meta-row');
  if(n.kind==='route'){
   const st=HumanLoopNode.statusMeta(n.stepStatus||n.caption);
   metaRow.append(el('span',n.badge||n.route,'inspector-pill is-code'),el('span',st.text,'card-flow-state tone-'+st.tone));
   if(n.planRevision)metaRow.append(el('span',`规划 v${n.planRevision}`,'inspector-pill'));
   if(n.active)metaRow.append(el('span','当前焦点','card-flow-branch-badge is-focus'));
   d.append(metaRow);
   block(n.step?'验收标准（Done When）':'阶段目标',n.raw?.done_when||n.raw?.goal||'未填写验收标准');
   if(n.step){
    const bWrap=el('div',undefined,'inspector-block');
    bWrap.append(el('h4',`本步骤打卡记录（${n.batches?.length||0}）`));
    if(n.batches?.length){
     const bList=el('div',undefined,'inspector-batch-list');
     for(const b of n.batches){
      const u=b.updates.find(x=>x.step_id===n.route);
      const uSt=HumanLoopNode.statusMeta(u?.status);
      const btn=el('button',undefined,'inspector-batch-item');btn.type='button';
      const top=el('div',undefined,'inspector-batch-head');
      top.append(el('strong',b.checkpoint_id),el('span',uSt.text,'card-flow-state tone-'+uSt.tone));
      btn.append(top,el('p',u?.summary||'查看本次打卡详情'));
      btn.onclick=()=>{const tid='batch-'+b.checkpoint_id+'-'+n.route;select(tid);canvas.focus(tid,true);};
      bList.append(btn);
     }
     bWrap.append(bList);
    }else{
     bWrap.append(el('p','本步骤尚未产生打卡记录。模型推进该步骤并提交打卡后将在此汇总。','inspector-empty-note'));
    }
    d.append(bWrap);
   }
  }else if(n.card){
   const c=n.card;
   const isPending=c.decision?.status==='pending';
   const st=isPending?{text:'待审批',tone:'paused'}:HumanLoopNode.statusMeta(n.updateStatus||c.decision?.status||'decided');
   metaRow.append(el('span',c.card_id,'inspector-pill is-code'),el('span',st.text,'card-flow-state tone-'+st.tone));
   if(n.route)metaRow.append(el('span','步骤 '+n.route,'inspector-pill'));
   if(c.created_at)metaRow.append(el('span',formatClockOfDay(c.created_at),'inspector-pill'));
   d.append(metaRow);
   if(n.raw?.summary&&n.raw.summary!==c.claimed_outcome)block('本步进展摘要',n.raw.summary);
   block('Agent 声明（尚需核对）',c.claimed_outcome);
   block('当前问题',c.problem);
   block('下一步计划',c.plan);
   const ev=c.objective_evidence||{};
   const evBox=el('div',undefined,'inspector-block');
   evBox.append(el('h4','客观证据'));
   evBox.append(el('p',`工具调用 ${ev.tools?.total??'未知'} 次 · 报错 ${ev.tools?.error_count??'未知'} 次`));
   for(const f of ev.discrepancy_flags||[]){const box=el('div',f.message,'flag');box.append(el('small',(f.source_event_ids||[]).join(' / ')));evBox.append(box);}
   for(const p of ev.workspace_diff?.patches||[]){const det=el('details');det.append(el('summary',p.path+' · '+p.change),el('pre',p.diff||(p.binary?'二进制文件':'无文本差异')));evBox.append(det);}
   d.append(evBox);
   if(c.decision?.guidance)block('已记录的人工指导',c.decision.guidance);
   if(c.decision?.status==='pending'&&!session.workflow){
    const guidance=el('textarea');guidance.value=drafts.get(sid+':'+c.card_id)||'';guidance.oninput=()=>drafts.set(sid+':'+c.card_id,guidance.value);guidance.placeholder='填写本次纠偏指导…';guidance.setAttribute('aria-label','本次纠偏指导');d.append(guidance);
    const row=el('div',undefined,'decision-actions');
    for(const [a,t] of [['continue','继续执行'],['guide','带指导放行'],['abort','终止']]){const b=el('button',t);b.disabled=demo;b.onclick=()=>mutate(`/api/sessions/${encodeURIComponent(sid)}/checkpoints/${encodeURIComponent(c.card_id)}/decide`,{action:a,guidance:guidance.value});row.append(b);}
    d.append(row);
   }
   const branch=el('button','⑂ 从此存档另开分支','inspector-branch-btn');branch.type='button';branch.disabled=demo;branch.onclick=async()=>{const ok=await UIForms.confirm({title:'从此存档另开分支',badge:c.card_id,message:'将创建独立分支工作区并保留当前存档上下文。',detail:'原工作区不受影响，可随时切回查看。',confirmText:'创建分支',cancelText:'取消'});if(!ok)return;try{const r=await api(`/api/sessions/${encodeURIComponent(sid)}/cards/${encodeURIComponent(c.card_id)}/branch`,{strategy:'copy',guidance:''});toast('已创建 '+r.session_id);await refresh();}catch(e){toast(e.message);}};d.append(branch);
  }else{
   block('已采集内容',n.raw?.goal||JSON.stringify(n.raw,null,2));
  }
  const problemPane=el('div',undefined,'node-inspector-pane');problemPane.id='node-pane-problem';problemPane.setAttribute('role','tabpanel');
  while(d.firstChild)problemPane.append(d.firstChild);
  const nextPane=el('div',undefined,'node-inspector-pane');nextPane.id='node-pane-next';nextPane.setAttribute('role','tabpanel');nextPane.append(el('p',n.card?.plan||'该节点没有额外提交的下一批动作；不根据轨迹推测计划。'));
  const guidePane=el('div',undefined,'node-inspector-pane');guidePane.id='node-pane-guidance';guidePane.setAttribute('role','tabpanel');
  if(n.card?.decision?.guidance){const gb=el('div',undefined,'inspector-block');gb.append(el('h4','该节点已记录的人工指导'),el('p',n.card.decision.guidance));guidePane.append(gb);}
  if(session.workflow){workflowBoard.attach(guidePane);}
  else guidePane.append(el('p',n.card?.decision?.guidance?'启用主计划审批后，指导与放行可在本分区直接操作。':'该节点尚无已记录的人工指导；启用主计划审批后可在本分区直接指导与放行。','inspector-empty-note'));
  const tabbar=el('div',undefined,'node-inspector-tabs');tabbar.setAttribute('role','tablist');tabbar.setAttribute('aria-label','节点详情分区');
  const panes=[problemPane,nextPane,guidePane];
  for(const [i,title]of ['问题与路线','下一批动作','指导与复核'].entries()){const tab=el('button',title);tab.type='button';tab.setAttribute('role','tab');tab.setAttribute('aria-controls',panes[i].id);tab.id='node-tab-'+i;panes[i].setAttribute('aria-labelledby',tab.id);tab.onclick=()=>{for(const [j,p]of panes.entries()){p.hidden=i!==j;tabbar.children[j].setAttribute('aria-selected',String(i===j));}};tabbar.append(tab);}
  d.append(tabbar,...panes);
  // 有待审批的主计划/打卡批次时，直接落在「指导与复核」，与原版断点面板同一落点。
  tabbar.children[workflowBoard.awaitingDecision()?2:0].click();
  const raw=el('details',undefined,'inspector-raw');raw.append(el('summary','查看原始节点数据 JSON'),el('pre',JSON.stringify(n.card||n.raw,null,2)));d.append(raw);
 }
 function openOptions(s=session){
  const d=document.createElement('dialog');d.className='form-dialog';
  const h=el('h2','会话设置'),close=el('button','关闭');close.type='button';
  const prefs=JSON.parse(localStorage.getItem('hlb.preview.sidebar.v1')||'{}');
  const name=el('input');name.value=prefs.aliases?.[s.session_id]||s.title||s.session_id;name.setAttribute('aria-label','自定义显示名称');
  const folderSel=el('select');folderSel.setAttribute('aria-label','所属文件夹');
  folderSel.append(new Option('未分类',''));
  for(const f of (prefs.folders||[]))folderSel.append(new Option(f.name,f.id));
  folderSel.value=prefs.assignments?.[s.session_id]||'';
  const mode=el('select');mode.setAttribute('aria-label','断点模式');
  for(const [v,t] of [['card','卡片断点'],['off','仅观测'],['auto_step','自动步数刹车']])mode.append(new Option(t,v));
  mode.value=s.breakpoint?.mode||'card';
  const save=el('button','保存设置','primary');save.type='button';
  save.onclick=async()=>{
   save.disabled=true;
   try{
    await api('/api/sessions/'+s.session_id+'/mode',{mode:mode.value,run_id:s.control?.host.active_run_id,epoch:s.control?.host.activation_epoch});
    const latest=JSON.parse(localStorage.getItem('hlb.preview.sidebar.v1')||'{}');
    latest.aliases=latest.aliases||{};latest.aliases[s.session_id]=name.value.trim()||s.title;
    latest.assignments=latest.assignments||{};
    if(folderSel.value)latest.assignments[s.session_id]=folderSel.value;else delete latest.assignments[s.session_id];
    localStorage.setItem('hlb.preview.sidebar.v1',JSON.stringify(latest));
    d.close();toast('会话设置已保存');await refresh();
   }catch(e){toast('保存失败：'+e.message);}finally{save.disabled=false;}
  };
  close.onclick=()=>d.close();
  d.append(h,el('p',s.external_session_id||'尚未绑定宿主 ID'),el('p',s.workspace_dir||'工作区未知'),el('label','自定义显示名称（跟随 dsh 模式不使用此名称）'),name,el('label','所属文件夹（自定义文件夹模式生效）'),folderSel,el('label','断点模式'),mode,save,close);
  document.body.append(d);d.onclose=()=>d.remove();d.showModal();
 }
 $('session-options').onclick=()=>session.session_id?openOptions():toast('请先选择一个会话');
 async function mutate(path,body){if(demo)return;try{await api(path,body);toast('操作已记录');await refresh();}catch(e){toast(e.message);}}
 async function refresh(){if(busy||demo)return;busy=true;const gen=generation;try{const h=await api('/api/health');const connText=$('connection-text');if(connText)connText.textContent='本地人工网关';else $('connection').textContent='已连接 · v'+h.version;$('connection').title='已连接 · v'+h.version;$('connection').classList.remove('is-offline');const data={tasks:[]};for(let page=0;page<taskPages;page++){const part=await api('/api/tasks?limit=100&offset='+page*100);data.tasks.push(...(part.tasks||[]));if(!part.next_offset)break;}if(gen!==generation||demo)return;
  const all=data.tasks||[];if(!all.some(s=>s.session_id===sid))sid=all[0]?.session_id||null;
  sidebar.update(all,sid);if(!refresh.catalogAt||Date.now()-refresh.catalogAt>15000){refresh.catalogAt=Date.now();api('/api/dsh/catalog').then(c=>sidebar.setCatalog(c)).catch(e=>toast(e.message));}
  if(!sid){session={};cards=[];events=[];family={};showHome(true);render();return;}
  const current=sid;const [a,b,c]=await Promise.all([api(`/api/sessions/${sid}`),api(`/api/sessions/${sid}/cards`),api(`/api/sessions/${sid}/trace`)]);if(gen!==generation||current!==sid||demo)return;session=a.session;if(session.host_key){session.control=await api('/api/hosts/'+session.host_key+'/binding');}family=a.family;cards=b.cards||[];events=c.events||[];render();
 }catch(e){const connText=$('connection-text');if(connText)connText.textContent='网关未连接';else $('connection').textContent='连接异常';$('connection').classList.add('is-offline');toast(e.message);}finally{busy=false;}}
 $('topbar-retry').onclick=async()=>{
  if(demo||!sid)return;
  if(session.task_id&&session.lifecycle==='draft'){await taskControls.action('start');return;}
  if(session.task_id&&session.lifecycle==='suspended'){await taskControls.action('resume');return;}
  await refresh();toast('已同步最新状态');
 };
 $('topbar-branch').onclick=async()=>{
  if(demo||!sid||!cards.length)return;
  const curNode=nodes.find(n=>n.id===selected);
  const targetCard=curNode?.card||cards[cards.length-1];
  if(!targetCard)return;
  const ok=await UIForms.confirm({title:'从存档创建冷启分支',badge:targetCard.card_id,message:`将从存档 ${targetCard.card_id} 创建独立冷启分支工作区。`,detail:'原工作区完整保留，后续可在新分支中绑定独立 dsh 会话继续执行。',confirmText:'创建冷启分支',cancelText:'取消'});
  if(!ok)return;
  try{const r=await api(`/api/sessions/${encodeURIComponent(sid)}/cards/${encodeURIComponent(targetCard.card_id)}/branch`,{strategy:'copy',guidance:''});toast('已创建冷启分支 '+r.session_id);await refresh();}catch(e){toast('创建分支失败：'+e.message);}
 };
 $('topbar-folder').onclick=()=>{if(!demo&&sid)openOptions(session);};
 $('topbar-export').onclick=()=>{
  if(demo||!sid)return;
  const url=session.task_id?`/api/tasks/${encodeURIComponent(session.task_id)}/export`:`/api/sessions/${encodeURIComponent(sid)}/trace`;
  window.open(url,'_blank','noopener');
 };
 $('topbar-delete').onclick=async()=>{
  if(demo||!session.task_id)return;
  const owned=session.control&&(session.control.host.active_task_id||session.control.host.pending_task_id)===session.task_id;
  const title=session.title||session.task_id;
  const ok=await UIForms.confirm({
   title:'删除观测任务',
   badge:owned?'观测中':'不可撤销',
   tone:'danger',
   message:owned?`任务「${title}」正在观测中，删除后将立即释放 dsh 自由聊天并永久移除本任务记录。`:`确定永久删除任务「${title}」吗？`,
   detail:'此操作不可撤销；仅清除 HumanLoop 侧的任务与轨迹记录，不会删除 dsh 原始聊天。',
   confirmText:'确认删除',
   cancelText:'保留任务'
  });
  if(!ok)return;
  try{
   const deletedTitle=session.title||session.task_id;
   const h=session.control.host;
   await HLBPendingWrites.send(api,`/api/tasks/${encodeURIComponent(session.task_id)}/delete`,{force:true,
    expected_binding_revision:h.binding_revision,expected_epoch:h.activation_epoch,expected_run_id:h.active_run_id});
   sid=null;session={};cards=[];events=[];family={};
   toast(`已删除任务「${deletedTitle}」`);
   await refresh();
  }catch(e){toast('删除失败：'+e.message);}
 };
 $('topbar-stop').onclick=async()=>{if(!demo&&session.task_id)await taskControls.action('stop');};
 $('pause').onclick=()=>session.task_id?taskControls.action('pause'):mutate(`/api/sessions/${encodeURIComponent(sid)}/pause`,{reason:'手动下断点'});
 $('manual-breakpoint-canvas').onclick=()=>$('pause').click();
 $('card-flow-reset').onclick=()=>{canvas.fit();};
 function applyCanvasSearch(focusFirst=false){
  const q=($('card-flow-search')?.value||'').trim().toLowerCase();
  let firstId=null;
  for(const elNode of $('world').querySelectorAll('[data-card-id]')){
   const id=elNode.dataset.cardId;
   const n=nodes.find(x=>x.id===id);
   const hay=n?[n.title,n.label,n.caption,n.route,n.card?.problem,n.card?.plan].filter(Boolean).join(' ').toLowerCase():'';
   const hit=!!q&&hay.includes(q);
   elNode.classList.toggle('search-hit',hit);
   if(hit&&!firstId)firstId=id;
  }
  if(focusFirst&&firstId){select(firstId);canvas.focus(firstId,true);}
 }
 $('card-flow-search').oninput=()=>applyCanvasSearch(false);
 $('card-flow-search').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();applyCanvasSearch(true);}};
 $('card-breakpoint-auto').onclick=async()=>{if(demo||!sid)return;const nextMode=session.breakpoint?.mode==='off'?'card':'off';await mutate(`/api/sessions/${encodeURIComponent(sid)}/mode`,{mode:nextMode,run_id:session.control?.host.active_run_id,epoch:session.control?.host.activation_epoch});};
 $('auth').onclick=async()=>{const t=await UIForms.prompt({title:'本机 Bridge 令牌设置',label:'访问令牌（留空则清除）',value:localStorage.getItem('hlb_token')||'',placeholder:'粘贴本机 Bridge 令牌…',detail:'令牌仅保存在当前浏览器的本地存储中，不会上传到任何外部服务。',confirmText:'保存令牌',cancelText:'取消',allowEmpty:true});if(t!==null){localStorage.setItem('hlb_token',t.trim());toast(t.trim()?'本机令牌已更新':'本机令牌已清除');refresh();}};
 $('refresh').onclick=()=>refresh();$('fit').onclick=()=>canvas.fit();$('plus').onclick=()=>canvas.zoom(canvas.state().scale*1.2);$('minus').onclick=()=>canvas.zoom(canvas.state().scale/1.2);function toggleCanvasFocus(force){const wrapper=$('canvas-workbench'),on=typeof force==='boolean'?force:!wrapper.classList.contains('canvas-focused');wrapper.classList.toggle('canvas-focused',on);$('focus').textContent=on?'退出专注':'专注画布';$('focus').setAttribute('aria-pressed',String(on));canvas.resize();}
 $('focus').onclick=()=>toggleCanvasFocus();
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!document.querySelector('dialog[open]')&&$('canvas-workbench').classList.contains('canvas-focused'))toggleCanvasFocus(false);});
 document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>switchView(b.dataset.view));
 const insClose=$('inspector-close');if(insClose)insClose.onclick=()=>{$('workspace').classList.add('is-inspector-hidden');canvas.resize();};
 document.querySelectorAll('[data-board-mode]').forEach(b=>b.onclick=()=>{boardMode=b.dataset.boardMode;localStorage.setItem('hlb.board.mode',boardMode);syncBoardVisibility();if(boardMode==='canvas'&&selected)canvas.focus(selected,true);});
 $('demo').onclick=()=>{showHome(false);demo=!demo;generation++;lastGraphSig='';lastDetailSig='';const connText=$('connection-text');if(connText)connText.textContent=demo?'离线演示 · 不执行操作':'本地人工网关';canvas.restore(null);$('demo').textContent=demo?'返回真实会话':'查看演示';if(!demo){refresh();return;}session={title:'登录失败排查 · 演示工作区',agent_kind:'dsh',workspace_dir:'D:/Project/demo-login',created_at:new Date(Date.now()-2163000).toISOString(),updated_at:new Date().toISOString(),routes:[{route_id:'R1',title:'定位与复现',goal:'复现登录失败，确认触发条件',status:'done'},{route_id:'R2',title:'实现修复',goal:'保留接口，只修复刷新逻辑',status:'active'},{route_id:'R3',title:'回归与交付',goal:'运行相关测试并核对改动',status:'planned'}],breakpoint:{mode:'card',status:'running',ops_since_card:4,readonly_ops_since_card:7,consecutive_errors:1}};cards=[{card_id:'C01',route_id:'R1',title:'确认 token 刷新触发条件',problem:'登录失败仅发生在过期会话',plan:'修改刷新路径',claimed_outcome:'milestone_passed',decision:{status:'decided',action:'guide',guidance:'保持公共接口不变，只修改内部实现'},objective_evidence:{tools:{total:12,error_count:0},discrepancy_flags:[]}},{card_id:'C02',route_id:'R2',title:'补丁已生成，等待复核',problem:'一个边界测试仍需核对',plan:'修正过期时间处理后再验证',claimed_outcome:'in_progress',decision:{status:'pending'},objective_evidence:{tools:{total:8,error_count:1},discrepancy_flags:[{message:'示例：相关测试尚未全部通过，不能标记完成。',source_event_ids:['demo-007']}],workspace_diff:{patches:[{path:'auth.py',change:'modified',diff:'示例 Diff：仅用于界面演示，不是真实代码改动'}]}}}];events=[{event_id:'demo-007',type:'hook_post',payload:{tool_name:'pwsh',failed:true,excerpt:'示例：边界测试失败'}}];family={nodes:[{session_id:'demo-root',title:'演示根会话'}]};sidebar.update([{session_id:'demo-root',title:session.title,created_at:session.created_at,agent_kind:'dsh',workspace_dir:'D:/Project/demo-login',card_count:2,breakpoint:session.breakpoint}],'demo-root',true);render();};
 const paneLayout=CanvasPaneLayout.mount($('workspace'),$('splitter'),()=>canvas.resize());
 showHome(!sid);collapse(localStorage.getItem('hlb.sidebar.collapsed')==='true');
 setInterval(updateClock,1000);
 if(new URLSearchParams(location.search).get('demo')==='1')$('demo').click();else refresh();setInterval(refresh,2500);
})();
