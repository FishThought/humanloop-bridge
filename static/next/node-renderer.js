'use strict';
globalThis.HumanLoopNode = {
 statusMeta(status) {
  const s = String(status || '').toLowerCase();
  const map = {
   pending: { text: '待执行', tone: 'pending' },
   planned: { text: '待执行', tone: 'pending' },
   in_progress: { text: '执行中', tone: 'running' },
   active: { text: '执行中', tone: 'running' },
   running: { text: '执行中', tone: 'running' },
   awaiting_review: { text: '待审批', tone: 'paused' },
   paused: { text: '待审批', tone: 'paused' },
   done: { text: '已完成', tone: 'done' },
   completed: { text: '已完成', tone: 'done' },
   decided: { text: '已放行', tone: 'done' },
   blocked: { text: '已阻塞', tone: 'danger' },
   failed: { text: '异常', tone: 'danger' },
   aborted: { text: '已终止', tone: 'danger' },
   skipped: { text: '已跳过', tone: 'muted' }
  };
  return map[s] || { text: status || '观测中', tone: 'pending' };
 },
 render(n, actions) {
  const el = (tag, cls, text) => {
   const e = document.createElement(tag);
   if (cls) e.className = cls;
   if (text !== undefined) e.textContent = text;
   return e;
  };
  const svg = (tag, attrs) => {
   const e = document.createElementNS('http://www.w3.org/2000/svg', tag);
   for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
   return e;
  };

  const box = el('article', 'canvas-node node card-flow-node ' + n.kind + (n.active ? ' is-active-step' : ''));
  const orbit = svg('svg', { viewBox: '0 0 250 112', preserveAspectRatio: 'none', 'aria-hidden': 'true', class: 'node-orbit' });
  orbit.append(
   svg('rect', { x: 3, y: 3, width: 244, height: 106, rx: 14, fill: 'none', class: 'node-orbit-base' }),
   svg('rect', { x: 3, y: 3, width: 244, height: 106, rx: 14, fill: 'none', pathLength: 100, class: 'node-orbit-tracer' })
  );
  box.append(orbit);

  const commands = el('div', 'node-command-bar');
  for (const [icon, label, key] of [
   ['▤', '查看节点详情', 'select'],
   ['⌖', '居中这个节点', 'focus'],
   ['≋', '查看关联轨迹', 'trace'],
   ['⑂', '从此存档开分支', 'branch']
  ]) {
   const b = el('button', 'node-command', icon);
   b.type = 'button';
   b.setAttribute('aria-label', label);
   b.append(el('span', 'node-command-tooltip', label));
   b.onclick = e => { e.stopPropagation(); actions[key](); };
   if (key === 'branch' && !n.card) {
    b.disabled = true;
    b.title = '此节点不是工作区存档';
   }
   commands.append(b);
  }
  box.append(commands);

  const button = el('button', 'canvas-node-select');
  button.type = 'button';
  button.title = n.title;

  const isCheckpoint = n.kind === 'checkpoint' || !!n.card;
  const badgeText = isCheckpoint ? 'CARD' : n.kind === 'route' ? 'STEP' : n.kind === 'live' ? 'LIVE' : 'GUIDE';
  const badgeCls = 'sim-node-badge' + (isCheckpoint ? ' is-card' : n.kind === 'live' ? ' is-live' : ' is-step');

  const heading = el('div', 'sim-node-heading');
  heading.append(el('strong', 'canvas-node-title', n.title), el('span', badgeCls, badgeText));

  const fields = el('div', 'sim-node-fields');
  if (n.kind === 'route') {
   const st = this.statusMeta(n.stepStatus || n.caption);
   fields.append(el('span','sim-field-token node-id-token',n.badge||n.route||'步骤'));
   fields.append(el('span', 'card-flow-state tone-' + st.tone, st.text));
   const summary = n.summary || n.raw?.done_when || n.raw?.goal || '';
   if (summary) fields.append(el('span', 'sim-field-token route-token', summary));
   if (n.active) fields.append(el('span', 'card-flow-branch-badge is-focus', '当前'));
  } else if (isCheckpoint) {
   fields.append(el('span','sim-field-token node-id-token',n.card?.card_id||n.badge||'存档'));
   if(n.route)fields.append(el('span','sim-field-token route-token','步骤 '+n.route));
   const isPending = n.card?.decision?.status === 'pending';
   const st = isPending ? { text: '待审批', tone: 'paused' } : this.statusMeta(n.updateStatus || n.card?.decision?.status || 'decided');
   fields.append(el('span', 'card-flow-state tone-' + st.tone, st.text));
   if (n.card?.snapshot?.available) fields.append(el('span', 'card-flow-branch-badge', '已存档'));
  } else {
   fields.append(el('span', 'card-flow-state tone-running', n.kind === 'guidance' ? '人工指导' : '实时'));
   if (n.caption) fields.append(el('span', 'sim-field-token route-token', n.caption));
  }

  const footer = el('div', 'sim-node-footer');
  if (n.kind === 'route') {
   const leftText = n.footerLeft || (n.planRevision ? `规划 v${n.planRevision}` : '阶段规划');
   const rightText = n.footerRight !== undefined ? n.footerRight : (typeof n.batchCount === 'number' ? (n.batchCount ? `${n.batchCount} 次打卡` : '尚无打卡') : '');
   footer.append(el('span', '', leftText), el('span', '', rightText));
  } else if (isCheckpoint) {
   const timeStr = n.card?.created_at ? new Date(n.card.created_at).toLocaleTimeString('zh-CN', { hour12: false }) : (n.footerLeft || '');
   const rightParts = [];
   if (n.card?.decision?.guidance) rightParts.push('含人工指导');
   else if (n.card?.decision?.status === 'pending') rightParts.push('待审批');
   else rightParts.push('阶段打卡');
   footer.append(el('span', '', timeStr || '阶段存档'), el('span', '', rightParts.join(' · ')));
  } else {
   footer.append(el('span', '', n.label || ''), el('span', '', n.route || ''));
  }

  button.append(heading, fields, footer);
  box.append(button, el('span', 'canvas-port port-in'), el('span', 'canvas-port port-out'));
  return box;
 }
};
