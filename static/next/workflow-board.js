'use strict';
/* 主计划审批与人工指导：不再单独开一个视图。
   面板复用原版 HumanLoop 的指导排版（历史指导 + 下一次执行/长期规划 + 决策按钮），
   直接挂在节点检查器的「指导与复核」分区里，和行为轨迹的「你的下一步」共用同一份 DOM。 */
globalThis.WorkflowBoard = {
 mount(api, notify, refresh, select) {
  const e = (tag, text, cls) => {
   const x = document.createElement(tag);
   if (text !== undefined) x.textContent = text;
   if (cls) x.className = cls;
   return x;
  };
  const PHASE_ZH = {
   awaiting_plan: '等待规划',
   awaiting_review: '等待审批',
   revising: '修订中',
   checkpoint_required: '等待打卡',
   running: '执行中',
   stopped: '已终止'
  };
  const STEP_ZH = {
   pending: '待执行',
   in_progress: '执行中',
   done: '已完成',
   completed: '已完成',
   blocked: '已阻塞',
   abandoned: '已放弃',
   skipped: '已跳过'
  };
  const TONE = status => (status === 'completed' || status === 'done') ? 'done'
   : status === 'in_progress' ? 'running'
   : status === 'blocked' || status === 'abandoned' ? 'danger'
   : status === 'skipped' ? 'muted' : 'pending';

  // 步骤与打卡矩阵仍留在画布区的「矩阵视图」里，作为画布的另一种排布，不另立视图。
  const matrix = e('div', undefined, 'workflow-matrix');
  matrix.id = 'workflow-matrix';
  const board = document.querySelector('.board');
  if (board) board.append(matrix);
  matrix.hidden = true;

  // 检查器里的常驻面板（真实 DOM，移动复用，不克隆）
  const review = e('div', undefined, 'workflow-review');
  review.id = 'workflow-review-panel';
  const once = e('textarea'), long = e('textarea');
  once.placeholder = '本次重新规划要优先完成什么？此指导仅作用于下一次模型生成。';
  long.placeholder = '本轮任务持续遵守的路线、约束或原则，直到撤销。';
  once.setAttribute('aria-label', '下一次执行的指导');
  long.setAttribute('aria-label', '长期规划');
  once.rows = 5; long.rows = 5;
  const revoke = e('div', undefined, 'workflow-guidance-list');

  let key = '', session = null, w = null, chosenRevision = null, editorTab = 'once', canDecideNow = false;
  let planBox = null, guideBox = null, actionBox = null, statusTag = null, planHeadTotal = null;

  async function act(op, body) {
   try {
    await api('/api/sessions/' + session.session_id + '/workflow/' + op, body);
    notify('操作已保存');
    await refresh();
   } catch (err) {
    notify('操作失败：' + err.message);
   }
  }

  function syncTabs(tabs, paneNext, paneLong) {
   const onNext = editorTab === 'once';
   tabs.children[0].setAttribute('aria-selected', String(onNext));
   tabs.children[1].setAttribute('aria-selected', String(!onNext));
   tabs.children[0].tabIndex = onNext ? 0 : -1;
   tabs.children[1].tabIndex = onNext ? -1 : 0;
   if (paneNext) paneNext.hidden = !onNext;
   if (paneLong) paneLong.hidden = onNext;
  }

  function renderPlan(plan) {
   if (!planBox) return;
   planBox.replaceChildren();
   const head = e('div', undefined, 'guidance-history-heading');
   const title = e('h4', plan ? `当前主计划（窗口 ${plan.window} · v${plan.revision}）` : '当前主计划');
   planHeadTotal = e('span', plan ? `${plan.steps.length} 步` : '未提交', 'guidance-total');
   head.append(title, planHeadTotal);
   planBox.append(head);
   if (w.plans.length > 1) {
    const pick = e('select');
    pick.className = 'workflow-revision-pick';
    pick.setAttribute('aria-label', '查看规划版本');
    for (const p of w.plans) pick.append(new Option(`窗口 ${p.window} / 规划 v${p.revision}`, String(p.revision)));
    pick.value = String(plan ? plan.revision : w.revision);
    pick.onchange = () => { chosenRevision = Number(pick.value); key = ''; draw(); };
    planBox.append(pick);
   }
   if (!plan) {
    planBox.append(e('div', '等待模型提交主计划；提交后将在此展示步骤、验收标准与最新打卡摘要。', 'guidance-history-empty'));
    return;
   }
   const list = e('div', undefined, 'review-step-list');
   const current = plan.revision === w.revision;
   const winBatches = w.batches.filter(b => b.window === plan.window);
   for (const s of plan.steps) {
    const state = current ? (w.steps.find(x => x.step_id === s.step_id) || s) : s;
    const active = current && (w.active_step_ids || []).includes(s.step_id);
    const item = e('button', undefined, 'review-step-item' + (active ? ' is-active' : ''));
    item.type = 'button';
    const head2 = e('div', undefined, 'review-step-head');
    head2.append(e('span', s.step_id, 'inspector-pill is-code'),
     e('strong', s.title, 'review-step-title'),
     e('span', STEP_ZH[state.status] || state.status || '待执行', 'card-flow-state tone-' + TONE(state.status)));
    head2.querySelector('.review-step-title').title = s.title;
    item.append(head2);
    if (s.done_when) item.append(e('p', '验收：' + s.done_when, 'review-step-done'));
    const latest = [...winBatches].reverse().find(b => (b.updates || []).some(u => u.step_id === s.step_id));
    if (latest) {
     const u = latest.updates.find(x => x.step_id === s.step_id);
     item.append(e('div', `${latest.checkpoint_id}：${u.summary}`, 'review-step-update'));
    }
    item.onclick = () => { if (typeof select === 'function') select('step-' + s.step_id); };
    list.append(item);
   }
   planBox.append(list);
  }

  function renderGuidance() {
   if (!guideBox) return;
   guideBox.replaceChildren();
   const active = w.guidance.filter(g => g.active && (g.scope !== 'once' || !g.acknowledged));
   const head = e('div', undefined, 'guidance-history-heading');
   head.append(e('h4', '生效中的指导'), e('span', `${active.length} 条`, 'guidance-total'));
   guideBox.append(head);
   revoke.replaceChildren();
   if (!active.length) {
    revoke.append(e('div', '暂无生效中的人工指导', 'guidance-history-empty'));
   } else {
    for (const g of active) {
     const item = e('div', undefined, 'card-guidance-item');
     const summary = e('div', undefined, 'guidance-document-summary');
     const gHead = e('div', undefined, 'guidance-document-head');
     gHead.append(e('span', g.scope === 'once' ? '下一次执行' : '长期规划', 'guidance-scope'));
     if (g.acknowledged) gHead.append(e('span', '已确认', 'guidance-number'));
     summary.append(gHead, e('div', g.text, 'guidance-document-title'));
     const label = e('label', undefined, 'guidance-revoke');
     const cb = e('input');
     cb.type = 'checkbox';
     cb.dataset.gid = g.id;
     cb.onchange = () => item.classList.toggle('is-pending', cb.checked);
     label.append(cb, e('span', '撤销'));
     item.append(summary, label);
     revoke.append(item);
    }
    guideBox.append(e('small', '勾选「撤销」可在本次放行/重规划时取消对应指导，旧指导不再作为放行依据。'));
   }
   guideBox.append(revoke);
  }

  function renderActions(canDecide, pending, revision) {
   if (!actionBox) return;
   actionBox.replaceChildren();
   if (!canDecide) {
    let calm;
    if (pending && session.task_id && session.control?.host.active_task_id !== session.task_id) {
     calm = `本批次 ${pending} 属于历史只读记录：该任务已退出观测，当时的审批结果已归档，此处不再受理新的放行或指导。`;
    } else if (pending && session.control?.mode !== 'active') {
     calm = `本批次 ${pending} 等待宿主重新接入后才能审批；当前宿主不在观测状态。`;
    } else if (w.phase === 'awaiting_plan') {
     calm = '等待模型提交主计划后，审批与指导入口将在此展开。';
    } else if (w.phase === 'running') {
     calm = '主计划已放行，模型正在执行；到达下一打卡点或手动下断点时将在此暂停审批。';
    } else {
     calm = '当前无待审批批次。';
    }
    actionBox.append(e('div', calm, 'task-inline-notice is-muted'));
    return;
   }
   const group = e('div', undefined, 'guidance-replan-group');
   group.append(e('div', '需要调整下一步时', 'guidance-group-label'));
   const tabs = e('div', undefined, 'guidance-editor-tabs');
   tabs.setAttribute('role', 'tablist');
   tabs.setAttribute('aria-label', '指导分类');
   const tabNext = e('button', '下一次执行');
   const tabLong = e('button', '长期规划');
   for (const b of [tabNext, tabLong]) { b.type = 'button'; b.setAttribute('role', 'tab'); }
   const paneNext = e('div', undefined, 'guidance-pane');
   paneNext.append(e('label', '下一次执行的指导', 'field-label'), once);
   const paneLong = e('div', undefined, 'guidance-pane');
   paneLong.append(e('label', '长期规划', 'field-label'), long);
   tabNext.onclick = () => { editorTab = 'once'; syncTabs(tabs, paneNext, paneLong); once.focus(); };
   tabLong.onclick = () => { editorTab = 'long'; syncTabs(tabs, paneNext, paneLong); long.focus(); };
   tabs.append(tabNext, tabLong);
   group.append(tabs, paneNext, paneLong);
   syncTabs(tabs, paneNext, paneLong);
   actionBox.append(group);

   const actions = e('div', undefined, 'card-breakpoint-actions');
   for (const [action, text, cls] of [
    ['continue', '直接放行', 'primary'],
    ['revise_continue', '指导 → 重规划后执行', ''],
    ['revise_review', '指导 → 重规划后复核', ''],
    ['abort', '终止', 'is-danger']
   ]) {
    const b = e('button', text, cls);
    b.type = 'button';
    b.onclick = async () => {
     if (action === 'abort') {
      const ok = await UIForms.confirm({
       title: '终止当前主计划',
       badge: `${pending} · v${revision}`,
       tone: 'danger',
       message: '确定终止本轮主计划审批并返回终止决策吗？',
       detail: '终止后 Agent 将收到中止信号，已产生的步骤与打卡记录仍完整保留。',
       confirmText: '确认终止',
       cancelText: '取消'
      });
      if (!ok) return;
     }
     const body = {
      run_id: session.control?.host.active_run_id,
      epoch: session.control?.host.activation_epoch,
      expected_binding_revision: session.control?.host.binding_revision,
      checkpoint_id: pending,
      plan_revision: revision,
      action,
      one_shot: once.value,
      persistent: long.value.split('\n').map(x => x.trim()).filter(Boolean),
      revoke: [...revoke.querySelectorAll('input:checked')].map(x => x.dataset.gid)
     };
     try {
      b.disabled = true;
      await HLBPendingWrites.send(api, '/api/sessions/' + session.session_id + '/workflow/decide', body);
      once.value = '';
      long.value = '';
      notify('审批已保存');
      await refresh();
     } catch (err) {
      notify('审批失败：' + err.message);
      b.disabled = false;
     }
    };
    actions.append(b);
   }
   actionBox.append(actions);
  }

  function drawMatrix() {
   matrix.replaceChildren();
   if (!w) { matrix.hidden = true; return; }
   const phaseText = PHASE_ZH[w.phase] || w.phase;
   const revisions = e('select');
   revisions.setAttribute('aria-label', '查看规划版本');
   for (const p of w.plans) revisions.append(new Option(`窗口 ${p.window} / 规划 v${p.revision}`, String(p.revision)));
   if (!w.plans.length) revisions.append(new Option('等待主计划', ''));
   revisions.value = chosenRevision && w.plans.some(p => p.revision === chosenRevision) ? String(chosenRevision) : String(w.revision);
   revisions.onchange = () => { chosenRevision = Number(revisions.value); key = ''; draw(); };
   const plan = w.plans.find(p => p.revision === Number(revisions.value)) || w.plans.find(p => p.revision === w.revision);
   const top = e('div', undefined, 'workflow-heading');
   top.append(e('b', `窗口 ${w.window} · 规划 v${w.revision} · ${phaseText}`), revisions);
   matrix.append(top);
   if (!plan) {
    matrix.append(e('p', '等待模型提交主计划（最多 ' + w.max_steps + ' 步）；提交后将在此暂停审批。'));
   } else {
    const table = e('table'), head = e('tr');
    head.append(e('th', '打卡批次'));
    const current = plan.revision === w.revision;
    for (const s of plan.steps) {
     const state = current ? (w.steps.find(x => x.step_id === s.step_id) || s) : s;
     const th = e('th');
     th.append(e('small', s.step_id), e('b', s.title), e('small', STEP_ZH[state.status] || state.status || '待执行'), e('small', s.done_when));
     if (current && (w.active_step_ids || []).includes(s.step_id)) th.className = 'active-step';
     head.append(th);
    }
    const thead = e('thead');
    thead.append(head);
    table.append(thead);
    for (const b of w.batches.filter(b => b.window === plan.window && b.revision <= plan.revision)) {
     const row = e('tr');
     row.append(e('th', b.checkpoint_id + ' / v' + b.revision));
     for (const s of plan.steps) {
      const td = e('td'), u = (b.updates || []).find(x => x.step_id === s.step_id);
      if (u) {
       const button = e('button');
       button.append(e('small', STEP_ZH[u.status] || u.status), e('b', u.summary));
       button.onclick = async () => {
        if (!b.source_session_id || b.source_session_id === session.session_id) {
         if (typeof select === 'function') select('batch-' + b.checkpoint_id + '-' + s.step_id);
         return;
        }
        try {
         const r = await api('/api/sessions/' + b.source_session_id + '/cards/' + b.checkpoint_id);
         await UIForms.alert({ title: '继承的历史批次（只读）', badge: b.checkpoint_id, message: r.card?.title || b.checkpoint_id, detail: JSON.stringify(r.card, null, 2), confirmText: '关闭' });
        } catch (err) {
         notify(err.message);
        }
       };
       td.append(button);
      }
      row.append(td);
     }
     table.append(row);
    }
    matrix.append(table);
    if (!w.batches.some(b => b.window === plan.window)) matrix.append(e('p', '本窗口暂无打卡批次。模型一次打卡可同时更新多个步骤。'));
   }
   const detail = e('details'), summary = e('summary', '查看主计划原始状态');
   detail.append(summary, e('pre', JSON.stringify({ session_id: session.session_id, revision: w.revision, phase: w.phase, steps: w.steps }, null, 2)));
   matrix.append(detail);
  }

  function drawReview() {
   if (!w) { review.hidden = true; return; }
   review.hidden = false;
   const phaseText = PHASE_ZH[w.phase] || w.phase;
   const pending = w.pending_card, revision = w.revision;
   const canDecide = !!pending && !(session.task_id && (session.control?.host.active_task_id !== session.task_id || session.control?.mode !== 'active'));
   canDecideNow = canDecide;
   review.classList.toggle('is-review-pending', canDecide);
   const tagText = pending ? `${phaseText} · v${w.revision} / ${pending}` : (w.revision ? `${phaseText} · v${w.revision}` : phaseText);
   if (statusTag) {
    const readOnly = !!pending && !canDecide;
    statusTag.textContent = readOnly ? `${tagText} · 历史只读` : tagText;
    statusTag.className = 'card-bp-tag' + (pending && canDecide ? '' : ' is-calm');
   }
   renderPlan(w.plans.find(p => p.revision === w.revision));
   renderGuidance();
   renderActions(canDecide, pending, revision);
  }

  function draw() {
   if (!w) {
    canDecideNow = false;
    if (matrix) matrix.hidden = true;
    review.hidden = true;
    document.body.classList.toggle('has-workflow', false);
    return;
   }
   document.body.classList.toggle('has-workflow', true);
   const signature = JSON.stringify([session.session_id, w.phase, w.revision, w.window, w.pending_card,
    w.active_step_ids, w.steps.map(s => [s.step_id, s.status]),
    w.guidance.map(g => [g.id, g.active, g.acknowledged]), w.batches.map(b => b.checkpoint_id),
    w.plans.map(p => [p.revision, p.window]), session.lifecycle,
    session.control?.host.binding_revision, session.control?.mode,
    session.control?.host.active_task_id === session.task_id]);
   drawMatrix();
   if (key === signature) return;
   key = signature;
   drawReview();
  }

  function buildShell() {
   review.replaceChildren();
   const head = e('div', undefined, 'workflow-review-head');
   const title = e('h3', '◆ 主计划审批与人工指导');
   statusTag = e('span', '等待规划', 'card-bp-tag is-calm');
   head.append(title, statusTag);
   const body = e('div', undefined, 'workflow-review-body');
   planBox = e('div', undefined, 'workflow-plan-block');
   guideBox = e('div', undefined, 'workflow-guidance-block');
   actionBox = e('div', undefined, 'workflow-action-block');
   body.append(planBox, guideBox, actionBox);
   review.append(head, body);
  }
  buildShell();

  // 面板在任何时候都只存在一份真实 DOM：默认停在检查器的备用挂点，
  // 选中节点时移进「指导与复核」分区，不复制、不克隆、不另开视图。
  const home = document.getElementById('workflow-review-home');
  if (home) home.append(review);

  return {
   panel() { return review; },
   attach(host) {
    const target = host || home;
    if (target && review.parentNode !== target) target.append(review);
   },
   hasWorkflow() { return !!w; },
   pendingCard() { return (w && w.pending_card) || null; },
   // 只有真正能审批时才把详情自动落到「指导与复核」，历史只读记录仍从问题与路线看起。
   awaitingDecision() { return canDecideNow && !!(w && w.pending_card); },
   render(s) {
    if (session?.session_id !== s.session_id) {
     once.value = '';
     long.value = '';
     chosenRevision = null;
     editorTab = 'once';
     key = '';
    }
    session = s;
    w = s.workflow || null;
    draw();
   },
   setMatrixVisible(value) { if (matrix) matrix.hidden = !value || !w; },
   enable: async (sid, max_steps = 5) => {
    if (session?.session_id !== sid) session = { session_id: sid };
    await act('configure', {
     max_steps,
     run_id: session.control?.host.active_run_id,
     epoch: session.control?.host.activation_epoch
    });
   }
  };
 }
};
