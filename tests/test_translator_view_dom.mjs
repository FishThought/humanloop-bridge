// A DOM behavior fixture, not a browser, model-quality run, or visual acceptance.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'

let checks = 0
class Element {
  constructor(tag = 'div') { this.tagName = tag; this.children = []; this.parentElement = null; this.dataset = {}; this.listeners = {}; this._text = ''; this.open = false; this.value = ''; this.hidden = false; this.className = ''; this.classList = { toggle: (name, on) => { const s = new Set(this.className.split(' ').filter(Boolean)); if (on) s.add(name); else s.delete(name); this.className = [...s].join(' ') } } }
  append(...nodes) { for (const n of nodes) this.insertBefore(n, null) }
  insertBefore(n, ref) { n.remove(); const i = ref === null ? this.children.length : this.children.indexOf(ref); assert.ok(i >= 0); this.children.splice(i, 0, n); n.parentElement = this }
  remove() { if (this.parentElement) { const p = this.parentElement; p.children.splice(p.children.indexOf(this), 1); this.parentElement = null } }
  replaceChildren(...nodes) { for (const n of [...this.children]) n.remove(); this._text = ''; this.append(...nodes) }
  set textContent(t) { this.replaceChildren(); this._text = String(t) }
  get textContent() { return this._text + this.children.map(n => n.textContent).join('') }
  set innerHTML(_) { throw Error('unsafe markup insertion') }
  addEventListener(k, f) { this.listeners[k] = f }
  click() { this.listeners.click?.({ target: this }); this.onclick?.({ target: this }) }
}
const read = name => fs.readFileSync(new URL('../translator/' + name, import.meta.url), 'utf8')
function runtime(payload = []) {
  const ids = ['tree', 'transitions', 'caption', 'status', 'sensitivity', 'notice', 'seq', 'evidence', 'archive', 'archiveText', 'arm', 'cut', 'data', 'position', 'alignment', 'facts', 'empty', 'pause', 'play', 'back', 'next']
  const nodes = new Map(ids.map(id => [id, new Element()]))
  nodes.get('sensitivity').value = 'quiet_guard'; nodes.get('data').textContent = Buffer.from(JSON.stringify(payload)).toString('base64')
  const actions = ['pause', 'cancel', 'step', 'resume', 'seek'].map(a => { const e = new Element('button'); e.dataset.action = a; return e })
  const timers = [], context = { document: { getElementById: id => nodes.get(id), createElement: tag => new Element(tag), querySelectorAll: () => actions }, TextDecoder, Uint8Array, console, location: { hash: '#fixture-token', pathname: '/' }, history: { replaceState() {} }, atob: s => Buffer.from(s, 'base64').toString('binary'), scrollY: 222, scrollX: 0, scrollTo(x, y) { this.scrollX = x; this.scrollY = y }, setInterval(fn) { timers.push(fn); return timers.length }, clearInterval() {} }
  vm.createContext(context); vm.runInContext(read('view.js'), context)
  return { nodes, context, timers }
}
const tree = () => ({ version: 1, through_seq: 2, now_caption: 'fixture: not model output', active_path: ['P1', 'A1', 'C1'], nodes: [
  { id: 'P1', kind: 'phase', parent_id: null, title: 'fixture phase', status: 'active', stability: 'tentative', outcome_line: 'fixture', refs: [] },
  { id: 'A1', kind: 'attempt', parent_id: 'P1', title: 'fixture attempt', status: 'active', stability: 'tentative', outcome_line: 'fixture', refs: [] },
  { id: 'C1', kind: 'cluster', parent_id: 'A1', title: 'fixture cluster', status: 'in_progress', stability: 'tentative', outcome_line: 'fixture', refs: [] },
] })
{
  const r = runtime(), state = { semantic_committed_seq: 2, raw_seen_seq: 3, static_visible_seq: 3, state: 'running', sensitivity: 'quiet_guard', replay_generation: 0, tree: tree(), batch_diff: [], boundary_markers: [], pending_events: 1, notice: null, error: null }
  r.context.fetch = async () => ({ ok: true, json: async () => structuredClone(state) })
  vm.runInContext(read('observer_app.js'), r.context)
  await new Promise(resolve => setImmediate(resolve))
  const view = r.context.HumanloopObserver.view, phase = view.entries.get('P1').root
  assert.equal(view.updates, 1); checks++
  phase.open = false; view.entries.get('P1').heading.click()
  state.raw_seen_seq = 9; state.static_visible_seq = 9
  await r.context.HumanloopObserver.refresh()
  assert.equal(view.updates, 1); assert.equal(view.entries.get('P1').root, phase); assert.equal(phase.open, false); checks++
  state.sensitivity = 'proactive_patrol'
  await r.context.HumanloopObserver.refresh(); assert.equal(view.updates, 1); checks++
  state.semantic_committed_seq = 4; state.tree.version = 2; state.tree.nodes[2].outcome_line = 'new outcome'
  r.nodes.get('evidence').textContent = 'older evidence being read'
  state.batch_diff = [{ node_id: 'C1', kind: 'status_changed' }]
  await r.context.HumanloopObserver.refresh()
  assert.equal(view.updates, 2); assert.equal(view.entries.get('P1').root, phase); assert.equal(phase.open, false); assert.equal(r.context.scrollY, 222); checks++
  assert.equal(r.nodes.get('evidence').textContent, 'older evidence being read'); checks++
  assert.ok(view.entries.get('C1').badges.textContent.includes('状态推进')); checks++
  r.nodes.get('evidence').textContent = 'future private evidence'
  state.semantic_committed_seq = -1; state.replay_generation = 1; state.tree = { version: 0, nodes: [] }
  await r.context.HumanloopObserver.refresh(); assert.equal(view.entries.size, 0); assert.equal(r.nodes.get('evidence').textContent, ''); checks++
}
{
  const r = runtime(), view = new r.context.HumanloopView.IntentView(r.nodes.get('tree'))
  const t = tree(); t.active_path = []; t.nodes[0].stability = 'settled'; t.nodes[0].title = '</script><img src=x onerror=alert(1)>'
  view.render(t, [{ node_id: 'P1', kind: 'settled' }], [{ node_id: 'P1', label: '<img>', advisory_note: 'only advisory', authority: 'advisory_only_not_tool_gate' }], 'first')
  assert.equal(view.entries.get('P1').root.open, false); checks++
  assert.equal(view.entries.get('P1').title.textContent, t.nodes[0].title); assert.equal(view.entries.get('P1').title.children.length, 0); checks++
  assert.ok(view.entries.get('P1').boundary.textContent.includes('only advisory')); checks++
  const before = view.updates; view.render(t, [], [], 'first'); assert.equal(view.updates, before); checks++
}
{
  const records = ['A1', 'A2', 'B1', 'B2'].flatMap(arm => [0, 1].map(i => ({ arm, cut: i, status: 'committed', tree: tree(), now_caption: arm + ' caption ' + i, batch_diff: [], boundary_markers: [], facts: [], alignment: { verdict: 'aligned', suggested_action: 'continue', findings: [] }, ask: null })))
  const r = runtime(records); vm.runInContext(read('review_app.js'), r.context)
  assert.equal(r.nodes.get('arm').children.length, 4); assert.equal(r.context.HumanloopReview.filtered().length, 2); checks++
  r.nodes.get('arm').value = 'B2'; r.nodes.get('arm').onchange(); assert.ok(r.nodes.get('caption').textContent.startsWith('B2')); checks++
  r.nodes.get('next').onclick(); assert.equal(r.nodes.get('caption').textContent, 'B2 caption 1'); checks++
  const updates = r.context.HumanloopReview.view.updates
  r.nodes.get('sensitivity').value = 'proactive_patrol'; r.nodes.get('sensitivity').onchange()
  assert.equal(r.context.HumanloopReview.view.updates, updates); assert.ok(r.nodes.get('alignment').textContent.includes('当前无须打扰')); checks++
  r.nodes.get('arm').value = 'A1'; r.nodes.get('arm').onchange(); assert.equal(r.nodes.get('caption').textContent, 'A1 caption 0'); checks++
  r.nodes.get('arm').value = 'B2'; r.nodes.get('arm').onchange(); assert.equal(r.nodes.get('caption').textContent, 'B2 caption 1'); checks++
}
console.log(JSON.stringify({ ok: true, checks, source: 'dom_fixture_not_browser', real_native_calls: 0 }))
