'use strict';
globalThis.TaskControls = {
 mount(api, notify, refresh, selectBranchHost, openReview) {
  const root = document.getElementById('task-control-strip') || document.createElement('section');
  root.className = 'task-control-strip';
  root.hidden = true;
  if (!root.parentNode) document.querySelector('main')?.append(root);
  let session = null;
  let controlPanel = null, panelTask = null, controlState = null, preview = null;
  const drafts = new Map();
  async function control(name, extra = {}) {
   const tid = session?.task_id;
   if (!tid || !controlState || controlState.task_id !== tid) throw Error('先读取当前控制状态');
   const c = controlState;
   const result = await HLBPendingWrites.send(api,'/api/tasks/' + tid + '/control', {action:name,
    run_id:c.run_id,epoch:c.epoch,binding_revision:c.binding_revision,...extra});
   if(panelTask===tid)controlState = result.control;
   return result;
  }
  function mountControl(s) {
   if (panelTask !== s.task_id) {
    panelTask = s.task_id; controlState = null; preview = null;
    controlPanel = e('details');controlPanel.append(e('summary','实时运行控制 · 不作用于历史快照'));
    const status=e('p','读取当前运行围栏后才能控制'),text=e('textarea');text.maxLength=8000;
    text.placeholder='给当前运行的指导（不是回到历史节点执行）';text.value=drafts.get(s.task_id)||'';
    text.oninput=()=>{drafts.set(s.task_id,text.value);preview=null;};
    const result=e('pre'),paths=e('textarea'),contractLabel=e('p'),workspaceInfo=e('pre'),receipts=e('p'),uncertain=e('section');
    paths.rows=4;paths.placeholder='每行一个受保护的绝对路径';
    let pathsDirty=false,review=null;
    paths.oninput=()=>{pathsDirty=true;preview=null;};
    const checked=(label)=>{const box=e('input');box.type='checkbox';const wrap=e('label');wrap.append(box,e('span',label));return {box,wrap};};
    const acceptWorkspace=checked('已核对暂停后工作区摘要变化'),acceptContract=checked('已核对当前版本合同'),acceptInflight=checked('接受未确认在途结果，先复核而非视作成功');
    const reviews=()=>({...(acceptWorkspace.box.checked&&review?{review_workspace_digest:review.digest}:{}),...(acceptContract.box.checked?{review_contract_version:controlState.contract.gate_revision??controlState.contract.version}:{}),...(acceptInflight.box.checked?{accept_unconfirmed:true}:{})});
    const button=(label,fn)=>{const b=e('button',label);b.onclick=async()=>{b.disabled=true;try{await fn();}catch(err){result.textContent=err.message;}finally{b.disabled=false;}};return b;};
    const refreshState=async()=>{const tid=panelTask;const current=await api('/api/tasks/'+tid+'/control');if(panelTask!==tid)return;controlState=current;
     status.textContent='实时 '+current.run_id+' · epoch '+current.epoch+' · 围栏 '+current.binding_revision+' · 闸门 '+current.gate+' · 在途 '+current.inflight_count+' · 回执未确认 '+current.unconfirmed_inflight;
     contractLabel.textContent='受保护路径 · 合同 v'+current.contract.version+' · 门禁 v'+(current.contract.gate_revision??current.contract.version)+' · 暂停时门禁 v'+(current.pause_contract_version??'未记录');
     if(!pathsDirty)paths.value=current.contract.protected_paths.join('\n');
     const r=current.delivery_receipt||{};receipts.textContent='已排队：'+(r.queued?'是':'未记录')+' → 已送达：'+(r.delivered?'是':'未确认')+' → 已回复：'+(r.replied==='confirmed'?'已实证':'未确认（宿主未提供关联事件）')+' → 树已更新：'+(r.tree_updated==='confirmed'?'同源已覆盖':'未确认（不重发指导）');
     uncertain.replaceChildren();const d=current.latest_delivery;
     if(d?.status==='uncertain'){
      uncertain.append(e('strong','投递未确认 · '+d.delivery_id),e('pre',d.text));
      for(const [value,label] of [['confirmed_delivered','已核对 dsh 收到'],['resend_explicitly','未收到，以新请求显式补发']])uncertain.append(button(label,async()=>{
       if(!await UIForms.confirm({title:label,message:'请先核对 dsh 对话；不会自动重发。',confirmText:label,cancelText:'取消'}))return;
       await control('resolve_uncertain',{delivery_id:d.delivery_id,resolution:value});await refreshState();
      }));
     }
    };
    controlPanel.append(status,receipts,button('刷新控制状态',refreshState),button('下一动作前暂停',async()=>{await control('pause');preview=null;review=null;acceptWorkspace.box.checked=false;acceptContract.box.checked=false;acceptInflight.box.checked=false;await refreshState();}),contractLabel,paths,
     button('保存受保护路径合同',async()=>{await control('contract',{contract:{protected_paths:paths.value.split('\n').map(x=>x.trim()).filter(Boolean)}});pathsDirty=false;preview=null;await refreshState();}),
     button('读取工作区漂移复核',async()=>{const before=controlState.workspace_capture;const r=await control('workspace_review');review=r.workspace_review;acceptWorkspace.box.checked=false;workspaceInfo.textContent=JSON.stringify({暂停时:before,当前:review},null,2);}),workspaceInfo,
     acceptWorkspace.wrap,acceptContract.wrap,acceptInflight.wrap,uncertain,text,
     button('预检指导（不发送）',async()=>{const r=await control('preflight',{text:text.value});preview=r;result.textContent=JSON.stringify(r,null,2);}),
     button('确认发送指导并继续',async()=>{if(!preview||preview.text!==text.value)throw Error('先预检当前指导');await control('guide',{text:text.value,preview_hash:preview.preview_hash,...reviews()});preview=null;await refreshState();}),
     button('不改指导直接继续',async()=>{await control('continue',reviews());await refreshState();}),result);
    if(globalThis.ContractWorkbench)controlPanel.append(ContractWorkbench.mount(api,s.task_id,()=>{preview=null;controlState=null;}));
    if(globalThis.GuidancePreview){
     const advisory=GuidancePreview.mount(api,s.task_id,()=>text.value),prior=text.oninput;
     text.oninput=event=>{prior?.(event);advisory.invalidate();};controlPanel.append(advisory.root);
    }
    if(globalThis.CodeReviewWorkbench)controlPanel.append(CodeReviewWorkbench.mount(api,s.task_id));
   }
   return controlPanel;
  }
  const e = (tag, text, cls) => {
   const n = document.createElement(tag);
   if (text !== undefined) n.textContent = text;
   if (cls) n.className = cls;
   return n;
  };
  const PHASE_ZH = {
   awaiting_plan: '等待模型规划',
   awaiting_review: '等待审批主计划',
   revising: '规划修订中',
   checkpoint_required: '等待阶段打卡',
   running: '执行中',
   stopped: '已终止'
  };

  async function action(name) {
   const s = session, b = s?.control;
   if (!s?.task_id || !b) return;
   if (['start','resume'].includes(name) && (s.task?.origin_task_id||s.task?.branch_source) && !s.task.run_ids.length && b.host.namespace==='branch') {
    selectBranchHost(s.task_id);
    return;
   }
   if (name === 'stop') {
    const owned = (b.host.active_task_id || b.host.pending_task_id) === s.task_id;
    const isDraft = s.lifecycle === 'draft' && !owned;
    const title = s.title || s.task_id;
    const ok = await UIForms.confirm({
     title: isDraft ? '取消草稿任务' : '退出当前观测',
     badge: isDraft ? '草稿' : '释放宿主',
     tone: 'warning',
     message: isDraft ? `确定取消尚未启动的草稿任务「${title}」吗？` : `确定停止观测任务「${title}」并释放 dsh 宿主吗？`,
     detail: isDraft ? '取消后任务将归入历史只读，不会影响 dsh 中的对话。' : '退出后 dsh 将恢复自由聊天；已有观测记录仍保留为历史只读，不会强杀正在执行的工具。',
     confirmText: isDraft ? '确认取消草稿' : '确认退出观测',
     cancelText: '再想想'
    });
    if (!ok) return;
   }
   if (name === 'finish') {
    const title = s.title || s.task_id;
    const ok = await UIForms.confirm({
     title: '标记任务完成',
     badge: '归档只读',
     tone: 'default',
     message: `确定将任务「${title}」标记为已完成吗？`,
     detail: '完成后会释放 dsh 宿主恢复自由聊天，本任务及轨迹转为历史只读。',
     confirmText: '标记完成',
     cancelText: '取消'
    });
    if (!ok) return;
   }
   try {
    await HLBPendingWrites.send(api,'/api/tasks/' + s.task_id + '/actions', {
     action: name,
     expected_binding_revision: b.host.binding_revision,
     expected_epoch: b.host.activation_epoch, expected_run_id: b.host.active_run_id
    });
    notify(name === 'pause' ? '已请求断点' : '操作已下发，等待宿主确认');
    await refresh();
   } catch (err) {
    notify('任务操作失败：' + err.message);
   }
  }

  return {
   action,
   render(s) {
    session = s;
    root.hidden = !s.task_id;
    if (!s.task_id) return;
    const b = s.control;
    const owned = b && (b.host.active_task_id || b.host.pending_task_id) === s.task_id;
    const connected = b?.host.connected_at && Date.now() / 1000 - b.host.connected_at < 15;
    const hasPlan = !!(s.workflow?.plans?.length);
    const phaseLabel = PHASE_ZH[s.workflow?.phase] || '等待模型规划';

    let badgeText = '未激活';
    let badgeTone = 'muted';
    if (!owned) {
     if (s.lifecycle === 'draft') { badgeText = '草稿 · 未启动'; badgeTone = 'paused'; }
     else if (s.lifecycle === 'suspended') { badgeText = '已挂起'; badgeTone = 'paused'; }
     else if (s.lifecycle === 'completed') { badgeText = '已完成'; badgeTone = 'done'; }
     else if (s.lifecycle === 'stopped') { badgeText = '已退出观测'; badgeTone = 'muted'; }
    } else if (!connected) {
     badgeText = '等待 dsh 重连'; badgeTone = 'paused';
    } else if (b.mode === 'closing') {
     badgeText = '正在释放宿主'; badgeTone = 'paused';
    } else if (b.mode === 'active') {
     badgeText = phaseLabel;
     badgeTone = s.workflow?.phase === 'running' ? 'running' : 'paused';
    } else {
     badgeText = '等待宿主接入'; badgeTone = 'paused';
    }

    const row = e('div', undefined, 'task-strip-main');
    const left = e('div', undefined, 'task-strip-left');
    left.append(e('span', badgeText, 'task-status-pill tone-' + badgeTone));

    // Objective summary strip with inline copy action
    const objective = (s.task?.objective || '').trim();
    if (objective) {
     const objText = e('span', objective, 'task-objective-text');
     objText.title = objective;
     const copyBtn = e('button', '复制目标', 'task-copy-btn');
     copyBtn.type = 'button';
     copyBtn.onclick = async () => {
      try { await navigator.clipboard.writeText(objective); notify('任务目标已复制'); }
      catch { notify(objective); }
     };
     left.append(objText, copyBtn);
    }

    const actionsRow = e('div', undefined, 'task-control-actions');
    const hostBusyOther = !!(b?.host.active_task_id || b?.host.pending_task_id) && !owned;
    const pendingReview = !!(s.workflow?.pending_card && owned && b?.mode === 'active');
    if (pendingReview && typeof openReview === 'function') {
     const revBtn = e('button', `◆ 前往审批 (${s.workflow.pending_card}) →`, 'primary is-review-cta');
     revBtn.type = 'button';
     revBtn.onclick = () => openReview();
     actionsRow.append(revBtn);
    }
    const addBtn = (name, label, cls = '', disabled = false) => {
     const btn = e('button', label, cls);
     btn.type = 'button';
     btn.disabled = disabled;
     btn.onclick = () => action(name);
     actionsRow.append(btn);
    };

    const notices = [];
    const delivery = s.task?.delivery;
    if (delivery) {
     let msg = '';
     let tone = 'info';
     if (delivery.status === 'queued') {
      if (!connected) {msg='目标宿主已离线，等待重新连接；任务已排队，无需重复创建。请在 dsh 加载所选会话。';tone='warn';}
      else if (b.host.busy) msg='目标宿主在线但正在执行，等待空闲后投递任务目标…';
      else if (b.host.applied_revision !== b.host.binding_revision) msg='目标宿主在线，正在等待确认本次绑定与规则同步…';
      else msg='目标宿主已同步，等待领取排队目标；尚未确认送达。';
     }
     else if (delivery.status === 'dispatching') msg = '正在向 dsh 投递任务目标，系统不会重复发送…';
     else if (delivery.status === 'uncertain') { msg = '投递结果未确认，请核对 dsh 对话；不会自动重发'; tone = 'warn'; }
     else if (delivery.status === 'delivered' && !hasPlan && owned) msg = '任务目标已送达 dsh，等待模型提交第 1 版主计划…';
     if (msg) {
      const note = e('div', msg, 'task-inline-notice is-' + tone);
      if (delivery.error) note.append(e('small', delivery.error));
      notices.push(note);
     }
    } else if (s.lifecycle === 'draft' && !owned) {
     notices.push(e('div', '尚未占用 dsh，宿主保持自由聊天；点击「启动任务」后会将目标发送给 dsh。', 'task-inline-notice is-info'));
    }

    if (s.task?.baseline_changed) {
     notices.push(e('div', '工作区基线已变化；恢复后模型须重新提交主计划复核。', 'task-inline-notice is-warn'));
    }

    if (s.lifecycle === 'draft' && !owned) {
     addBtn('start', '▶ 启动任务', 'primary', hostBusyOther);
     addBtn('stop', '取消草稿', 'is-subtle');
    } else if (s.lifecycle === 'suspended' && !owned) {
     addBtn('resume', '▶ 恢复观测', 'primary', hostBusyOther);
     addBtn('finish', '标记完成');
    } else if (owned) {
     const closing = b.mode === 'closing';
     addBtn('suspend', '挂起任务', '', closing);
     addBtn('finish', '标记完成', '', closing);
    } else {
     left.append(e('span', '历史只读记录 · 节点与轨迹完整保留', 'task-strip-readonly'));
    }

    row.append(left);
    if (actionsRow.childElementCount) row.append(actionsRow);
    root.replaceChildren(row, ...notices);
    if(globalThis.ReaderLinks)root.append(ReaderLinks.mount(api,s.task_id));
    if (owned && b.mode === 'active') root.append(mountControl(s));
   }
  };
 }
};
