'use strict';
globalThis.AttachDialog = {
 mount(api,onAttach,notify){
  const e=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
  const dialog=e('dialog',undefined,'attach-dialog');
  const top=e('div',undefined,'attach-heading');
  const heading=e('h2','选择 dsh 会话 · 新建观测任务');
  const close=e('button','关闭 ×');close.type='button';close.onclick=()=>dialog.close();
  top.append(heading,close);

  const scope=e('p','只读发现当前用户的工作区与 dsh 会话。仅创建不打扰 dsh；创建并启动会把任务目标作为用户消息发送给所选 dsh 会话。');
  const tools=e('div',undefined,'attach-tools');
  const work=e('select');work.setAttribute('aria-label','选择 dsh 工作区');
  const search=e('input');search.type='search';search.placeholder='搜索会话名称、工作区或 ID…';search.setAttribute('aria-label','搜索全部 dsh 会话');
  const refresh=e('button','重新扫描');refresh.type='button';
  tools.append(work,search,refresh);

  const status=e('p'),results=e('div',undefined,'attach-results');

  const taskNameWrap=e('div',undefined,'attach-task-name');
  const taskNameLabel=e('label','任务名称（可选）');
  const taskNameInput=e('input');taskNameInput.type='text';taskNameInput.maxLength=80;taskNameInput.placeholder='留空则使用所选 dsh 会话名称…';taskNameInput.setAttribute('aria-label','任务名称（可选）');
  const objectiveInput=e('textarea');objectiveInput.setAttribute('aria-label','任务目标');objectiveInput.placeholder='任务目标（留空使用任务名称）';objectiveInput.maxLength=16000;
  taskNameWrap.append(taskNameLabel,taskNameInput,e('label','任务目标'),objectiveInput);

  const optionsRow=e('div',undefined,'attach-options-row');
  const label=e('label','断点模式 '),mode=e('select');mode.setAttribute('aria-label','接入断点模式');
  for(const [v,t] of [['card','卡片断点'],['off','仅观测（自动放行）'],['auto_step','自动步数刹车（15次 / 连错3次）']])mode.append(new Option(t,v));
  label.append(mode);
  const managed=e('input');managed.type='checkbox';managed.checked=true;
  const managedLabel=e('label',undefined,'attach-check');managedLabel.append(managed,e('span','启用主计划审批（默认最多 5 步，已有主计划不重置）'));
  optionsRow.append(label,managedLabel);

  const note=e('p','接入宿主不创建任务；同一宿主可有多个历史任务，同一时刻只控制一个。创建任务后自动关闭此窗口。');
  const footer=e('div',undefined,'attach-footer');
  const chosen=e('p','尚未选择 dsh 会话','attach-chosen');
  const footerActions=e('div',undefined,'attach-footer-actions');
  const connect=e('button','创建并开始观测','primary');connect.type='button';connect.disabled=true;
  const createOnly=e('button','仅创建');createOnly.type='button';createOnly.disabled=true;
  footerActions.append(createOnly,connect);
  footer.append(chosen,footerActions);

  dialog.append(top,scope,tools,status,results,taskNameWrap,optionsRow,note,footer);
  document.body.append(dialog);

  let resumeTaskId=null;
  let data={workspaces:[],sessions:[]},selected=null,intent='session',preferredId=null;

  function draw(){
   const q=search.value.trim().toLocaleLowerCase();
   const ws=new Map(data.workspaces.map(w=>[w.id,w]));
   const items=data.sessions
    .filter(s=>!s.is_blank&&(!work.value||s.workspace_id===work.value)&&[s.title,s.id,s.workspace_dir,ws.get(s.workspace_id)?.title].some(v=>String(v||'').toLocaleLowerCase().includes(q)))
    .sort((a,b)=>(Date.parse(b.created_at)||0)-(Date.parse(a.created_at)||0));
   status.textContent=`发现 ${data.workspaces.length} 个工作区 / ${data.sessions.length} 个会话 · 当前匹配 ${items.length} 个`+(data.errors?.length?` · ${data.errors.length} 项读取失败`:'');
   results.replaceChildren();
   for(const s of items){
    const b=e('button',undefined,'attach-result'+(s.id===selected?' selected':''));
    b.type='button';b.setAttribute('aria-pressed',String(s.id===selected));
    b.append(
     e('strong',s.title||s.id),
     e('small',(ws.get(s.workspace_id)?.title||'工作区未知')+' · '+(s.archived?'已归档':s.is_subagent?'子会话':'宿主会话')),
     e('small',s.created_at?'开始 '+new Date(s.created_at).toLocaleString('zh-CN'):'开始时间未知'),
     e('small',s.id)
    );
    b.onclick=()=>{selected=s.id;chosen.textContent='已选择：'+(s.title||s.id);connect.disabled=false;createOnly.disabled=false;draw();};
    results.append(b);
   }
   if(!items.length)results.append(e('p','没有匹配的 dsh 会话。'));
  }

  async function scan(){
   status.textContent='正在读取本地 dsh 目录…';refresh.disabled=true;
   try{
    data=await api('/api/dsh/catalog');
    work.replaceChildren(new Option('全部工作区',''));
    for(const w of data.workspaces)work.append(new Option(`${w.title} (${w.session_count})`,w.id));
    if(preferredId&&data.sessions.some(s=>s.id===preferredId)){
     const hit=data.sessions.find(s=>s.id===preferredId);
     selected=hit.id;
     chosen.textContent='已预选当前会话：'+(hit.title||hit.id);
     connect.disabled=false;createOnly.disabled=false;
    }
    draw();
   }catch(err){status.textContent='扫描失败：'+err.message;}
   finally{refresh.disabled=false;}
  }

  work.onchange=draw;search.oninput=draw;refresh.onclick=scan;

  async function submit(launch){
   if(!selected)return;
   connect.disabled=true;createOnly.disabled=true;
   try{
    const r=await api('/api/dsh/attach',{external_session_id:selected});
    if(intent==='session'){
     dialog.close();notify('宿主已收录，任务数不变，仍为自由聊天');await onAttach({...r.host,session_id:r.host.host_key},{intent});return;
    }
    if(intent==='resume'){
     await HLBPendingWrites.send(api,'/api/tasks/'+resumeTaskId+'/bind-host',{host_key:r.host.host_key,expected_binding_revision:r.host.binding_revision});
     const loaded=await api('/api/sessions/'+resumeTaskId);dialog.close();notify('分支宿主已绑定，尚未启动；请再显式点击启动任务。');await onAttach(loaded.session,{intent});return;
    }
    const title=taskNameInput.value.trim()||r.host.title||'新观测任务';
    const objective=objectiveInput.value.trim()||title;
    const result=await api('/api/tasks',{host_key:r.host.host_key,title,objective,request_id:crypto.randomUUID(),expected_binding_revision:r.host.binding_revision,max_steps:5,activate:launch,launch});
    const loaded=await api('/api/sessions/'+result.task_id);
    dialog.close();notify(launch?'任务已创建，正在等待 dsh 接入并投递目标；投递状态见任务面板':'任务已保存，尚未启动；点击启动任务后才会控制 dsh');await onAttach(loaded.session,{intent});
   }catch(err){notify('创建失败：'+err.message);}
   finally{connect.disabled=!selected;createOnly.disabled=!selected;}
  };

  connect.onclick=()=>submit(true);createOnly.onclick=()=>submit(false);

  return {
   open(nextIntent='session',defaultExternalId=null,taskId=null){
    resumeTaskId=taskId;
    intent=nextIntent==='resume'?'resume':nextIntent==='task'?'task':'session';
    preferredId=defaultExternalId||null;
    selected=null;
    taskNameInput.value='';objectiveInput.value='';
    search.value='';
    chosen.textContent='尚未选择 dsh 会话';
    connect.disabled=true;
    heading.textContent=intent==='resume'?'选择分支宿主 · 请先在 dsh 打开隔离分支工作区':intent==='task'?'新建观测任务 · 选择 dsh 会话':'接入调试 · 选择 dsh 会话';
    connect.textContent=intent==='resume'?'绑定并恢复分支':intent==='task'?'创建并启动':'接入并打开调试';
    createOnly.hidden=intent!=='task';createOnly.disabled=true;
    taskNameWrap.hidden=intent!=='task';optionsRow.hidden=true;optionsRow.style.display='none';
    dialog.showModal();
    scan();
   },
   close(){dialog.close();}
  };
 }
};
