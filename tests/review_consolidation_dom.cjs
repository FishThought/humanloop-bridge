// Offline DOM check for the consolidated review panel (no browser, no network writes).
'use strict';
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

class Node {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.children = [];
    this.parentNode = null;
    this._text = '';
    this.className = '';
    this.id = '';
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.type = '';
    this.rows = 0;
    this.title = '';
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this.checked = false;
    this.tabIndex = 0;
    const self = this;
    this.classList = {
      toggle(name, on) {
        const set = new Set(String(self.className).split(/\s+/).filter(Boolean));
        const state = on === undefined ? !set.has(name) : !!on;
        if (state) set.add(name); else set.delete(name);
        self.className = [...set].join(' ');
      },
      add(n) { this.toggle(n, true); },
      remove(n) { this.toggle(n, false); },
      contains(n) { return String(self.className).split(/\s+/).includes(n); }
    };
  }
  append(...items) {
    for (const item of items) {
      if (item && item.parentNode) {
        const idx = item.parentNode.children.indexOf(item);
        if (idx >= 0) item.parentNode.children.splice(idx, 1);
      }
      if (item && item !== this) { item.parentNode = this; }
      this.children.push(item);
    }
  }
  appendChild(item) { this.append(item); return item; }
  replaceChildren(...items) { for (const c of this.children) if (c && c.parentNode === this) c.parentNode = null; this.children = []; this._text = ''; this.append(...items); }
  set textContent(v) { this._text = String(v); for (const c of this.children) if (c) c.parentNode = null; this.children = []; }
  get textContent() { return this._text + this.children.map(c => (c && c.textContent) || '').join(''); }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === 'id') this.id = String(v); }
  getAttribute(k) { return this.attributes[k]; }
  addEventListener(k, fn) { this.listeners[k] = fn; }
  querySelectorAll(sel) {
    const out = [];
    const match = (el) => {
      if (sel === 'input:checked') return el.tagName === 'INPUT' && !!el.checked;
      if (sel.startsWith('.')) return String(el.className).split(/\s+/).includes(sel.slice(1));
      return el.tagName === sel.toUpperCase();
    };
    const walk = (el) => { for (const c of el.children) { if (c && c.tagName) { if (match(c)) out.push(c); walk(c); } } };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  contains(node) { let p = node; while (p) { if (p === this) return true; p = p.parentNode; } return false; }
  click() { if (this.disabled) return; if (this.onclick) this.onclick(); }
}

const ids = {};
const document = {
  body: new Node('body'),
  createElement: (t) => new Node(t),
  createElementNS: (ns, t) => new Node(t),
  getElementById: (id) => ids[id] || (ids[id] = new Node('div')),
  querySelector: (sel) => (sel === '.board' ? ids.__board : null),
  querySelectorAll: () => []
};
ids.__board = new Node('div');
ids['workflow-review-home'] = new Node('div');
ids['workflow-review-home'].id = 'workflow-review-home';

const calls = [];
async function api(path, body) { calls.push([path, body]); return { ok: true }; }
const notify = (m) => calls.push(['notify', m]);
const refresh = async () => { calls.push(['refresh']); };
const decisions = [];
const UIForms = {
  confirm: async () => true,
  alert: async () => true
};
const HLBPendingWrites = { send: async (apiFn, path, body) => { decisions.push([path, body]); return {}; } };

const context = { console, document, UIForms, HLBPendingWrites, JSON, Number, String, Math, Set, Map, Option: function Option(text, value) { const o = new Node('option'); o.textContent = text; o.value = value; return o; } };
context.window = context;
context.globalThis = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync('static/next/workflow-board.js', 'utf8'), context);

const board = context.WorkflowBoard.mount(api, notify, refresh, (id) => calls.push(['select', id]));

const workflow = {
  enabled: true, phase: 'awaiting_review', revision: 2, approved_revision: 0, window: 1, max_steps: 5,
  steps: [
    { step_id: 'S1', title: '读取模块现状', done_when: '已用 read 读完四个文件', status: 'completed' },
    { step_id: 'S2', title: '实现排序与报告', done_when: '新函数空输入有明确行为', status: 'in_progress' },
    { step_id: 'S3', title: '编写并跑通测试', done_when: '测试命令 0 失败', status: 'pending' }
  ],
  plans: [
    { revision: 1, window: 1, steps: [{ step_id: 'S1', title: '读取模块现状', done_when: 'x', status: 'completed' }], reason: '' },
    { revision: 2, window: 1, steps: [
      { step_id: 'S1', title: '读取模块现状', done_when: '已用 read 读完四个文件', status: 'completed' },
      { step_id: 'S2', title: '实现排序与报告', done_when: '新函数空输入有明确行为', status: 'in_progress' },
      { step_id: 'S3', title: '编写并跑通测试', done_when: '测试命令 0 失败', status: 'pending' }
    ], reason: '按操作员指导细化' }
  ],
  batches: [
    { source_session_id: 'hl-x', checkpoint_id: 'C01', revision: 1, window: 1, updates: [{ step_id: 'S1', status: 'completed', summary: '读完 app.py 与 test_app.py' }] }
  ],
  active_step_ids: ['S2'],
  pending_card: 'C02',
  guidance: [
    { id: 'g-aaa', text: '保持接口不变，只改内部实现', scope: 'session', active: true, acknowledged: false },
    { id: 'g-bbb', text: '这一次先跑 py_compile', scope: 'once', active: true, acknowledged: true }
  ],
  decisions: {}, used_ids: ['S1', 'S2', 'S3'], review_after_revision: true
};

const session = {
  session_id: 'hl-2586d5a15cc7', task_id: 'hl-2586d5a15cc7', lifecycle: 'open', title: '测试任务',
  workflow,
  control: { mode: 'active', host: { active_task_id: 'hl-2586d5a15cc7', pending_task_id: null, active_run_id: 'run-1', activation_epoch: 1, binding_revision: 7 } }
};

board.render(session);

const root = ids['workflow-review-home'];
assert.equal(root.children.length, 1, 'panel lives once in the fallback host before any node is selected');
const panel = root.children[0];
assert.ok(panel.textContent.includes('主计划审批与人工指导'), 'panel heading present');
assert.ok(panel.textContent.includes('读取模块现状'), 'plan steps rendered');
assert.ok(panel.textContent.includes('验收：新函数空输入有明确行为'), 'done_when rendered');
assert.ok(panel.textContent.includes('C01：读完 app.py 与 test_app.py'), 'latest batch summary rendered');
assert.ok(panel.textContent.includes('保持接口不变，只改内部实现'), 'active guidance rendered');
assert.ok(!panel.textContent.includes('这一次先跑 py_compile'), 'acknowledged once guidance is not listed as still active');

const buttons = panel.querySelectorAll('button').filter(b => ['直接放行', '指导 → 重规划后执行', '指导 → 重规划后复核', '终止'].includes(b.textContent));
assert.equal(buttons.length, 4, 'four decision buttons kept, got ' + buttons.map(b => b.textContent).join('|'));

// Move into the inspector's 指导与复核 pane, exactly like app.js does.
const pane = new Node('div');
pane.id = 'node-pane-guidance';
board.attach(pane);
assert.equal(pane.children.length, 1, 'panel moved into the guidance pane');
assert.equal(root.children.length, 0, 'panel is not duplicated in the fallback host');
assert.equal(document.body.children.filter(c => c.className === 'workflow-review').length, 0, 'no clone left behind');

// Re-attach must be idempotent (no duplicate).
board.attach(pane);
assert.equal(pane.children.length, 1, 're-attach does not duplicate the panel');

// Free-text guidance + decision payload.
const areas = pane.querySelectorAll('textarea');
assert.equal(areas.length, 2, 'one-shot and long-term guidance inputs');
areas[0].value = '先把排序函数的空列表行为写进测试';
areas[1].value = '保持 README 与 config.json 同步\n每个阶段结束都要跑测试';
const revokeBox = pane.querySelectorAll('input')[0];
revokeBox.checked = true;
revokeBox.dataset.gid = 'g-aaa';

const release = buttons.find(b => b.textContent === '直接放行');
release.click();
setTimeout(() => {
  assert.equal(decisions.length, 1, 'one decision submitted');
  const [path, body] = decisions[0];
  assert.equal(path, '/api/sessions/hl-2586d5a15cc7/workflow/decide');
  assert.equal(body.checkpoint_id, 'C02');
  assert.equal(body.plan_revision, 2);
  assert.equal(body.action, 'continue');
  assert.equal(body.one_shot, '先把排序函数的空列表行为写进测试');
  assert.deepEqual(body.persistent, ['保持 README 与 config.json 同步', '每个阶段结束都要跑测试']);
  assert.deepEqual(body.revoke, ['g-aaa']);
  assert.equal(body.run_id, 'run-1');
  assert.equal(body.epoch, 1);
  assert.equal(body.expected_binding_revision, 7);

  // Running phase: no decision buttons, calm notice instead.
  board.render({ ...session, workflow: { ...workflow, phase: 'running', pending_card: null } });
  const liveButtons = pane.children[0].querySelectorAll('button').filter(b => b.textContent === '直接放行');
  assert.equal(liveButtons.length, 0, 'no release button while running');
  assert.ok(pane.children[0].textContent.includes('主计划已放行'), 'running notice shown');

  // Not-owned task: cannot decide, and the notice says so explicitly.
  board.render({ ...session, workflow: { ...workflow, phase: 'awaiting_review', pending_card: 'C02' }, control: { mode: 'active', host: { active_task_id: 'other-task', active_run_id: 'r', activation_epoch: 1, binding_revision: 2 } } });
  const notOwnedText = pane.children[0].textContent;
  assert.ok(notOwnedText.includes('历史只读') || notOwnedText.includes('等待宿主重新接入'), 'not-owned state explains itself: ' + notOwnedText.slice(0, 200));
  assert.equal(pane.children[0].querySelectorAll('button').filter(b => b.textContent === '直接放行').length, 0, 'no release button for a non-owned task');

  // No workflow: panel hides and reports nothing pending.
  board.render({ session_id: 'hl-x', lifecycle: 'open' });
  assert.equal(board.hasWorkflow(), false);
  assert.equal(board.pendingCard(), null);
  assert.equal(pane.children[0].hidden, true, 'panel hidden without workflow');

  // Matrix view is opt-in and hides itself when there is no workflow.
  const matrix = ids.__board.children.find(c => c && c.id === 'workflow-matrix');
  assert.ok(matrix, 'matrix view mounted on the board');
  board.setMatrixVisible(true);
  board.render(session);
  board.setMatrixVisible(true);
  assert.equal(matrix.hidden, false);
  board.setMatrixVisible(false);
  assert.equal(matrix.hidden, true);

  console.log(JSON.stringify({
    ok: true,
    measured: {
      decision_buttons: buttons.length,
      guidance_inputs: areas.length,
      panel_copies: pane.children.length,
      decide_payload: decisions[0][1]
    }
  }));
}, 10);
