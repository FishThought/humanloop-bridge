/* Dual-tab sidebar: Session List (original full features) + Task List (Global / Current Session). */
(() => {
 'use strict';
 const KEY='hlb.preview.sidebar.v1';
 const node=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
 const tip=(el,text)=>{if(text){el.dataset.tooltip=text;el.dataset.tooltipPlacement='top';}return el;};

 function load(){
  try{
   const x=JSON.parse(localStorage.getItem(KEY)||'{}');
   return {
    folders:Array.isArray(x.folders)?x.folders.filter(f=>typeof f.id==='string'&&typeof f.name==='string'):[],
    assignments:x.assignments&&typeof x.assignments==='object'?x.assignments:{},
    aliases:x.aliases&&typeof x.aliases==='object'?x.aliases:{},
    sort:x.sort==='name'?'name':'time',
    collapsed:x.collapsed&&typeof x.collapsed==='object'?x.collapsed:{},
    taskScope:(x.taskScope==='by_session'||x.taskScope==='session')?'by_session':'status'
   };
  }catch{return {folders:[],assignments:{},aliases:{},sort:'time',collapsed:{},taskScope:'status'};}
 }

 function timestamp(s){const t=Date.parse(s.created_at||s.updated_at||'');return Number.isFinite(t)?t:null;}
 function sorted(items,mode){
  return items.slice().sort((a,b)=>
   (mode==='name'?String(a.title||a.session_id).localeCompare(String(b.title||b.session_id),'zh-CN',{numeric:true}):0)
   ||((timestamp(b)??-Infinity)-(timestamp(a)??-Infinity))
   ||String(a.session_id).localeCompare(String(b.session_id))
  );
 }
 function timeLabel(s){
  const t=timestamp(s);
  return t===null?'开始时间未知':new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date(t));
 }
 function shortTime(s){
  const t=timestamp(s);
  return t===null?'开始时间未知':new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(t));
 }

 function classifyTask(s){
  if(s.lifecycle==='draft')return {bucket:'attention',label:'尚未启动',tone:'attention',readOnly:false};
  if(s.lifecycle==='suspended')return {bucket:'attention',label:'已挂起',tone:'attention',readOnly:false};
  if(['completed','stopped','cancelled'].includes(s.lifecycle))return {bucket:'history',label:s.lifecycle==='completed'?'已完成':'已退出',tone:'history',readOnly:true};
  const phase=String(s.workflow?.phase||'').toLowerCase();
  const bpStatus=String(s.breakpoint?.status||'').toLowerCase();
  const rawStatus=String(s.status||'').toLowerCase();
  if(['stopped','finished','completed','aborted','archived'].includes(phase)||['stopped','finished','completed','aborted','archived'].includes(bpStatus)||['stopped','finished','completed','aborted','archived'].includes(rawStatus)){
   return {bucket:'history',label:({stopped:'已退出',finished:'已完成',completed:'已完成',aborted:'已终止',archived:'已归档'})[phase||bpStatus||rawStatus]||'历史记录',tone:'history',readOnly:true};
  }
  if(['awaiting_plan','awaiting_review','revising','checkpoint_required','suspended','paused'].includes(phase)||['paused','must_checkpoint','suspended'].includes(bpStatus)){
   const label=({awaiting_plan:'待规划',awaiting_review:'待审批',revising:'修订中',checkpoint_required:'待打卡',suspended:'已挂起',paused:'待审批',must_checkpoint:'待打卡'})[phase||bpStatus]||'待处理';
   return {bucket:'attention',label,tone:'attention',readOnly:false};
  }
  if(phase==='running'||bpStatus==='running'){
   return {bucket:'running',label:'进行中',tone:'running',readOnly:false};
  }
  return {bucket:'history',label:'已归档',tone:'history',readOnly:true};
 }

 const GROUPS=[
  {id:'running',title:'进行中',empty:'暂无运行中的任务'},
  {id:'attention',title:'待审与挂起',empty:'暂无待审批或已挂起任务'},
  {id:'history',title:'历史观测',empty:'暂无历史观测记录',badge:'只读'}
 ];

 globalThis.SessionSidebar={sorted,timeLabel,classifyTask,mount(root,callbacks){
  let prefs=load(),sessions=[],active=null,folder='all',view=localStorage.getItem('hlb.sidebar.view')==='tasks'?'tasks':'sessions',query='',demo=false,lastKey='',catalog={workspaces:[],sessions:[]},hostMode=localStorage.getItem('hlb.grouping')==='host';
  const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch{callbacks.notify?.('本地分类保存失败：浏览器存储不可用');}};

  // Top dual tab: 会话列表 / 任务列表
  const tabs=node('div',undefined,'sidebar-switch');tabs.setAttribute('role','tablist');tabs.setAttribute('aria-label','左栏视图');
  const tabDefs=[['sessions','会话列表'],['tasks','任务列表']];
  const tabButtons=tabDefs.map(([v,label],i)=>{
   const b=node('button',label);b.type='button';b.setAttribute('role','tab');
   b.onclick=()=>{view=v;localStorage.setItem('hlb.sidebar.view',v);draw();};
   b.onkeydown=e=>{if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();tabButtons[1-i].click();tabButtons[1-i].focus();}};
   tabs.append(b);return b;
  });

  // Session-tab controls (restored original controls)
  const grouping=node('select');grouping.setAttribute('aria-label','收录方式');
  grouping.append(new Option('自定义文件夹与名称','custom'),new Option('跟随 dsh 工作区与名称','host'));
  grouping.value=hostMode?'host':'custom';
  grouping.onchange=()=>{hostMode=grouping.value==='host';localStorage.setItem('hlb.grouping',grouping.value);folder='all';draw();};

  // Task CTA (shared by both tabs: registering the host happens inside the task flow)
  const createTaskBtn=node('button','＋ 新建观测任务','sidebar-create');
  createTaskBtn.type='button';createTaskBtn.onclick=()=>{
   const cur=sessions.find(s=>s.session_id===active);
   callbacks.create('task',cur?.external_session_id||null);
  };

  const scopeSwitch=node('div',undefined,'task-scope-switch');scopeSwitch.setAttribute('role','tablist');scopeSwitch.setAttribute('aria-label','任务分组方式');
  const scopeButtons=[
   ['status','按状态','按进行中 / 待审与挂起 / 历史观测分组查看全部任务'],
   ['by_session','按 dsh 会话','按所属 dsh 会话分组查看每个会话下的观测任务']
  ].map(([id,label,help])=>{
   const b=tip(node('button',label),help);b.type='button';b.dataset.scope=id;b.setAttribute('role','tab');
   b.onclick=()=>{prefs.taskScope=id;save();draw();};
   scopeSwitch.append(b);return b;
  });

  const scopeBanner=node('div',undefined,'task-scope-banner');

  // Shared heading (count + sort) & search
  const heading=node('div',undefined,'sidebar-heading'),count=node('span'),sort=node('div',undefined,'session-sort-switch');
  for(const [id,label] of [['time','时间'],['name','名称']]){
   const b=node('button',label);b.type='button';
   b.onclick=()=>{prefs.sort=id;save();draw();};b.dataset.sort=id;sort.append(b);
  }
  heading.append(count,sort);

  const search=node('input');search.type='search';search.setAttribute('aria-label','搜索列表');
  search.oninput=()=>{query=search.value.trim().toLocaleLowerCase();draw();};

  // Session-tab folder section (restored original folder area)
  const folderHeading=node('div',undefined,'folder-heading');
  const newFolder=node('button','＋ 新建');newFolder.type='button';
  const folderToggle=node('button','▾ 文件夹','folder-toggle');folderToggle.type='button';
  let foldersHidden=localStorage.getItem('hlb.folders.hidden')==='true';
  folderToggle.setAttribute('aria-expanded',String(!foldersHidden));
  folderToggle.onclick=()=>{foldersHidden=!foldersHidden;localStorage.setItem('hlb.folders.hidden',String(foldersHidden));draw();};
  folderHeading.append(folderToggle,newFolder);
  newFolder.onclick=async()=>{
   const name=await UIForms.text('新建文件夹','文件夹名称','',v=>prefs.folders.some(f=>f.name===v)?'同名文件夹已存在':'');
   if(name===null)return;
   prefs.folders.push({id:'f-'+crypto.randomUUID(),name});save();draw();callbacks.notify(`文件夹「${name}」已创建`);
  };
  const folders=node('div',undefined,'folder-list');

  // Main scrollable list
  const list=node('div',undefined,'session-list');list.setAttribute('aria-label','列表内容');

  const moreTasks=node('button','加载更多任务');moreTasks.onclick=()=>callbacks.loadMoreTasks?.();
  root.replaceChildren(tabs,grouping,createTaskBtn,scopeSwitch,scopeBanner,heading,search,folderHeading,folders,list,moreTasks);

  function host(s){return (catalog.sessions||[]).find(x=>x.id===s.external_session_id);}
  function wsNameById(wid){return (catalog.workspaces||[]).find(w=>w.id===wid)?.title||'';}
  function folderNameOf(s){
   if(hostMode){const wid=s._workspaceId||host(s)?.workspace_id;return wid?wsNameById(wid):'';}
   const id=prefs.assignments[s.session_id];
   return prefs.folders.find(f=>f.id===id)?.name||'';
  }
  function assigned(s){
   if(hostMode)return s._workspaceId||host(s)?.workspace_id||null;
   const id=prefs.assignments[s.session_id];
   return prefs.folders.some(f=>f.id===id)?id:null;
  }
  function displayName(s){return hostMode?(s._hostTitle||host(s)?.title||s.title||s.session_id):(prefs.aliases?.[s.session_id]||s.title||s.session_id);}
  function taskDisplayName(s){return prefs.aliases?.[s.session_id]||s.title||s.session_id;}
  function hostSessionInfo(s){
   const h=host(s);
   const title=h?.title||(s.external_session_id?s.external_session_id.slice(0,22):'未绑定宿主会话');
   const ws=h?.workspace_id?wsNameById(h.workspace_id):(s.workspace_dir?s.workspace_dir.split(/[\\/]/).filter(Boolean).pop():'');
   const key=s.external_session_id||('unbound:'+(s.workspace_dir||'none'));
   return {key,title,ws};
  }

  function buildHostPool(){
   return (catalog.sessions||[]).filter(h=>!h.archived&&!h.is_subagent&&!h.is_blank).map(h=>({session_id:'dsh:'+h.id,external_session_id:h.id,title:h.title,_hostTitle:h.title,_workspaceId:h.workspace_id,workspace_dir:h.workspace_dir||'',agent_kind:'dsh',created_at:h.created_at,breakpoint:{status:'unattached'},_unattached:true}));
  }

  function renderSessionView(scroll){
   search.placeholder='搜索文件夹、工作区或会话…';
   const pool=buildHostPool();
   const shownFolders=hostMode?(catalog.workspaces||[]).map(w=>({id:w.id,name:w.title})):prefs.folders;
   folderHeading.hidden=false;folders.hidden=foldersHidden;
   folderToggle.textContent=foldersHidden?(hostMode?'▸ 工作区':'▸ 文件夹'):(hostMode?'▾ 工作区':'▾ 文件夹');
   folderToggle.setAttribute('aria-expanded',String(!foldersHidden));
   newFolder.hidden=hostMode;

   const itemMatchesQuery=s=>!query||[displayName(s),s.title,s.session_id,s.external_session_id,s.workspace_dir,s.agent_kind,folderNameOf(s)].some(v=>String(v||'').toLocaleLowerCase().includes(query));

   folders.replaceChildren();
   const allFolders=[{id:'all',name:'全部会话'},{id:'unfiled',name:'未分类'},...shownFolders];
   for(const f of allFolders){
    const inFolder=s=>f.id==='all'||(f.id==='unfiled'?!assigned(s):assigned(s)===f.id);
    const matchingInFolder=pool.filter(s=>inFolder(s)&&itemMatchesQuery(s));
    const folderNameHit=!!query&&String(f.name||'').toLocaleLowerCase().includes(query);
    if(query&&!['all','unfiled'].includes(f.id)&&!folderNameHit&&!matchingInFolder.length)continue;
    const displayCount=query?matchingInFolder.length:pool.filter(inFolder).length;
    const row=node('div',undefined,'folder-row');
    const b=node('button',`${f.id==='all'?'≡':f.id==='unfiled'?'·':'▱'} ${f.name} (${displayCount})`,'folder-item'+(f.id===folder?' active':''));
    b.type='button';b.onclick=()=>{folder=f.id;draw();};row.append(b);
    if(!hostMode&&!['all','unfiled'].includes(f.id)){
     const rename=tip(node('button','⋯','folder-more'),'重命名文件夹');rename.type='button';
     rename.setAttribute('aria-label','管理文件夹 '+f.name);
     rename.onclick=async()=>{
      const name=await UIForms.text('重命名文件夹','文件夹名称',f.name,v=>prefs.folders.some(x=>x.id!==f.id&&x.name===v)?'同名文件夹已存在':'');
      if(name===null)return;
      f.name=name;save();draw();callbacks.notify(`文件夹已重命名为「${name}」`);
     };
     row.append(rename);
    }
    folders.append(row);
   }

   const visible=sorted(
    pool.map(s=>({...s,title:displayName(s)})).filter(s=>(folder==='all'||(folder==='unfiled'?!assigned(s):assigned(s)===folder))&&itemMatchesQuery(s)),
    prefs.sort
   );
   count.textContent=`${hostMode?'dsh 会话':'工作会话'} ${visible.length}/${pool.length}`;
   list.className='session-list';
   list.replaceChildren();
   for(const s of visible){
    const isUnattached=!!s._unattached;
    const wrap=node('article',undefined,'session-card'+(active===s.session_id?' active':'')+(isUnattached?' is-readonly':''));
    const b=node('button',undefined,'session-select');
    b.type='button';b.dataset.sid=s.session_id;
    const bp=s.breakpoint||{};
    const status=isUnattached?'dsh 已有 · 点击接入':(({awaiting_plan:'等待规划',awaiting_review:'待审批',revising:'修订中',checkpoint_required:'待打卡',stopped:'已终止'})[s.workflow?.phase]||({paused:'待审批',must_checkpoint:'待打卡',running:'执行中',aborted:'已终止',stopped:'已停止'})[bp.status]||s.status||'未知状态');
    const titleEl=node('strong',s.title||s.session_id);
    const meta=node('span',undefined,'session-meta-row');
    const state=node('span','● '+status,'session-status '+(isUnattached?'tone-history':(bp.status||'unknown')));
    meta.append(node('span',s.agent_kind||'dsh'),state);
    if(s.parent_session_id)meta.append(node('span','⑂'));
    const time=node('time',shortTime(s),'session-start');
    if(timestamp(s)!==null)time.dateTime=new Date(timestamp(s)).toISOString();
    b.append(titleEl,meta,time);
    b.onclick=()=>{
     if(isUnattached&&callbacks.openHostSession)callbacks.openHostSession(s.external_session_id,s.title);
     else callbacks.select(s.session_id,'sessions',{readOnly:false});
    };
    wrap.append(b);
    if(!isUnattached){
     const options=tip(node('button','⚙','session-settings'),'会话设置：修改显示名称、文件夹与断点模式');
     options.type='button';options.setAttribute('aria-label','会话设置 '+(s.title||s.session_id));
     options.onclick=e=>{e.stopPropagation();callbacks.options(s);};
     wrap.append(options);
    }
    list.append(wrap);
   }
   if(!visible.length)list.append(node('p',query?'没有匹配的文件夹或会话。':'此分类暂无会话。','sidebar-empty'));
   list.scrollTop=scroll;
  }

  function renderTaskView(scroll){
   search.placeholder='搜索任务名称、dsh 会话或状态…';
   folderHeading.hidden=true;folders.hidden=true;
   scopeBanner.hidden=true;
   const scope=prefs.taskScope==='by_session'?'by_session':'status';
   scopeButtons.forEach(b=>{
    const on=b.dataset.scope===scope;
    b.classList.toggle('active',on);b.setAttribute('aria-selected',String(on));
   });

   const scoped=sessions.filter(s=>demo||s.task_id);
   const enriched=scoped.map(s=>({
    ...s,
    displayTitle:taskDisplayName(s),
    hostInfo:hostSessionInfo(s),
    taskMeta:classifyTask(s)
   }));
   const visible=sorted(
    enriched.filter(s=>!query||[s.displayTitle,s.title,s.hostInfo.title,s.hostInfo.ws,s.session_id,s.workspace_dir,s.agent_kind,s.taskMeta.label].some(v=>String(v||'').toLocaleLowerCase().includes(query))),
    prefs.sort
   );

   count.textContent=`${scope==='by_session'?'按 dsh 会话':'按状态'} ${visible.length}/${scoped.length}`;
   list.className='session-list task-groups';
   list.replaceChildren();

   if(!visible.length){
    list.append(node('p',query?'没有匹配的观测任务。':'暂无观测任务，点上方「＋ 新建观测任务」创建。','sidebar-empty'));
    list.scrollTop=scroll;
    return;
   }

   const buildCard=(s,showHostTag)=>{
    const isActive=active===s.session_id;
    const card=node('article',undefined,`session-card task-card tone-${s.taskMeta.tone}${isActive?' active':''}${s.taskMeta.readOnly?' is-readonly':''}`);
    const btn=node('button',undefined,'session-select');
    if(s.taskMeta.readOnly)tip(btn,'历史观测 · 默认只读查看，不会打断当前运行任务');
    btn.type='button';btn.dataset.sid=s.session_id;

    const titleEl=node('strong',s.displayTitle);
    titleEl.title=s.displayTitle;
    const meta=node('span',undefined,'session-meta-row');
    meta.append(node('span','● '+s.taskMeta.label,'session-status tone-'+s.taskMeta.tone));
    if(showHostTag)meta.append(node('span',s.hostInfo.title,'task-host-tag'));
    else meta.append(node('span',s.agent_kind||'dsh'));
    if(s.parent_session_id)meta.append(node('span','⑂'));

    const foot=node('span',undefined,'task-card-foot');
    const time=node('time',shortTime(s),'session-start');
    if(timestamp(s)!==null)time.dateTime=new Date(timestamp(s)).toISOString();
    foot.append(time);
    if(s.taskMeta.readOnly)foot.append(node('span','只读查看','task-readonly-pill'));

    btn.append(titleEl,meta,foot);
    btn.onclick=()=>callbacks.select(s.session_id,'tasks',{readOnly:s.taskMeta.readOnly,bucket:s.taskMeta.bucket});
    card.append(btn);

    const options=tip(node('button','⚙','session-settings'),'任务设置：修改显示名称与断点模式');
    options.type='button';options.setAttribute('aria-label','任务设置 '+s.displayTitle);
    options.onclick=e=>{e.stopPropagation();callbacks.options(s);};
    card.append(options);
    return card;
   };

   if(scope==='by_session'){
    const byHost=new Map();
    for(const s of visible){
     const k=s.hostInfo.key;
     if(!byHost.has(k))byHost.set(k,{key:k,title:s.hostInfo.title,ws:s.hostInfo.ws,items:[],hasActive:false,latest:0});
     const g=byHost.get(k);
     g.items.push(s);
     if(s.session_id===active)g.hasActive=true;
     const ts=timestamp(s)||0;if(ts>g.latest)g.latest=ts;
    }
    const hostGroups=[...byHost.values()].sort((a,b)=>(b.hasActive-a.hasActive)||(b.latest-a.latest)||a.title.localeCompare(b.title,'zh-CN'));
    for(const hg of hostGroups){
     const colKey='host:'+hg.key;
     const isCollapsed=!!prefs.collapsed[colKey]&&!query;
     const section=node('section',undefined,'task-group task-group-host'+(isCollapsed?' is-collapsed':''));

     const gHead=node('button',undefined,'task-group-head');
     gHead.type='button';gHead.setAttribute('aria-expanded',String(!isCollapsed));
     const gLeft=node('span',undefined,'task-group-title');
     gLeft.append(node('span',isCollapsed?'▸':'▾','task-group-caret'),node('span',hg.title,'task-group-host-name'));
     if(hg.ws)gLeft.append(node('span',hg.ws,'task-group-sub'));
     gHead.title=hg.ws?`${hg.title} · ${hg.ws}`:hg.title;
     gHead.append(gLeft,node('span',String(hg.items.length),'task-group-count'));
     gHead.onclick=()=>{prefs.collapsed[colKey]=!isCollapsed;save();draw();};
     section.append(gHead);

     const gBody=node('div',undefined,'task-group-body');
     gBody.hidden=isCollapsed;
     for(const s of hg.items)gBody.append(buildCard(s,false));
     section.append(gBody);
     list.append(section);
    }
    list.scrollTop=scroll;
    return;
   }

   for(const g of GROUPS){
    const groupItems=visible.filter(s=>s.taskMeta.bucket===g.id);
    const isCollapsed=!!prefs.collapsed[g.id]&&!query;
    const section=node('section',undefined,'task-group task-group-'+g.id+(isCollapsed?' is-collapsed':''));

    const gHead=node('button',undefined,'task-group-head');
    gHead.type='button';gHead.setAttribute('aria-expanded',String(!isCollapsed));
    const gLeft=node('span',undefined,'task-group-title');
    gLeft.append(node('span',isCollapsed?'▸':'▾','task-group-caret'),node('span',undefined,'task-group-dot dot-'+g.id),node('span',g.title));
    if(g.badge)gLeft.append(node('span',g.badge,'task-group-ro'));
    gHead.append(gLeft,node('span',String(groupItems.length),'task-group-count'));
    gHead.onclick=()=>{prefs.collapsed[g.id]=!isCollapsed;save();draw();};
    section.append(gHead);

    const gBody=node('div',undefined,'task-group-body');
    gBody.hidden=isCollapsed;

    if(!groupItems.length){
     gBody.append(node('div',g.empty,'task-group-empty'));
    }else{
     for(const s of groupItems)gBody.append(buildCard(s,true));
    }
    section.append(gBody);
    list.append(section);
   }
   list.scrollTop=scroll;
  }

  function draw(){
   const scroll=list.scrollTop;
   const isSessions=view==='sessions';
   grouping.hidden=!isSessions;
   moreTasks.hidden=isSessions;
   scopeSwitch.hidden=isSessions;
   if(isSessions)scopeBanner.hidden=true;
   createTaskBtn.disabled=demo;

   tabButtons.forEach((b,i)=>{
    const yes=(i===0)===isSessions;
    b.setAttribute('aria-selected',String(yes));b.tabIndex=yes?0:-1;
    b.textContent=(i?'任务列表':'会话列表')+' '+(i?sessions.filter(s=>demo||s.task_id).length:catalog.sessions?.length||0);
   });
   sort.querySelectorAll('button').forEach(b=>{
    b.classList.toggle('active',b.dataset.sort===prefs.sort);
    b.setAttribute('aria-pressed',String(b.dataset.sort===prefs.sort));
   });

   if(isSessions)renderSessionView(scroll);
   else renderTaskView(scroll);
  }

  return {
   setCatalog(c){catalog=c||{workspaces:[],sessions:[]};draw();},
   register(id){if(prefs.folders.some(f=>f.id===folder)){prefs.assignments[id]=folder;save();}},
   update(all,sid,isDemo=false){
    prefs=load();
    const key=JSON.stringify([all,sid,isDemo,prefs,view,hostMode]);
    if(key===lastKey)return;
    lastKey=key;sessions=all;active=sid;demo=isDemo;draw();
   }
  };
 }};
})();
