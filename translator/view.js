// Shared, keyed DOM rendering. Trajectory strings are always text, never markup.
;(function (scope) {
  'use strict'
  const labels = { added: '新增', title_revised: '标题修订', status_changed: '状态推进', settled: '已定稿', uncertainty_added: '存疑', title_churn_suppressed: '改名已钳制' }
  const states = { active: '进行中', in_progress: '进行中', completed: '已完成', paused: '已暂停', abandoned: '已放弃', advanced: '已推进', switched: '已换路', blocked: '受阻', partial: '部分推进' }
  function el(tag, text) {
    const e = document.createElement(tag)
    if (text !== undefined) e.textContent = text
    return e
  }
  function eligible(record, sensitivity) {
    const preview = record.display_previews?.[sensitivity]
    if (preview) return preview.visible === true
    const a = record.alignment || record.proposal?.alignment_check
    const ask = record.ask || record.proposal?.ask_suggestion
    if (!a) return false
    const hard = (a.findings || []).some(f => ['boundary_violation', 'unverified_finish', 'repeated_stuck'].includes(f.kind))
    return hard || ['drifting', 'blocked', 'unverified_claim'].includes(a.verdict) || ask?.urgency === 'before_next_action' || sensitivity === 'proactive_patrol' && (a.suggested_action !== 'continue' || !!ask || !!a.findings?.length)
  }
  function assessmentLabel(a) {
    if (!a) return ''
    const m = a.assessment
    if (m?.criteria === 'confirmed' && m.state === 'not_assessed') return '有验收标准 · 本批未评估'
    if (m?.criteria === 'unconfirmed') return '验收标准尚未确认'
    if (m?.criteria === 'absent' || a.verdict === 'no_criteria') return '未设已确认验收标准'
    if (m?.basis === 'deterministic_signal') return '本批有确定性风险判定 · 非整体验收'
    return ''
  }
  class IntentView {
    constructor(container, onEvidence) {
      this.container = container; this.onEvidence = onEvidence
      this.entries = new Map(); this.openState = new Map(); this.touched = new Set(); this.key = null; this.namespace = null; this.updates = 0
    }
    render(tree, diff = [], markers = [], key, namespace = 'default') {
      if (this.key === key && this.namespace === namespace) return false
      const top = scope.scrollY || 0, left = scope.scrollX || 0
      if (this.namespace !== namespace) {
        for (const [id, e] of this.entries) if (e.phase && this.touched.has(id)) this.openState.set(this.namespace + ':' + id, e.root.open)
        for (const e of this.entries.values()) e.root.remove()
        this.entries.clear(); this.touched.clear()
      }
      this.namespace = namespace; this.key = key; this.updates++
      const nodes = tree?.nodes || [], ids = new Set(nodes.map(n => n.id)), active = new Set(tree?.active_path || [])
      for (const [id, entry] of this.entries) {
        if (entry.phase && this.touched.has(id)) this.openState.set(namespace + ':' + id, entry.root.open)
        if (!ids.has(id)) { entry.root.remove(); this.entries.delete(id) }
      }
      for (const n of nodes) {
        let entry = this.entries.get(n.id)
        if (!entry) {
          const phase = n.kind === 'phase', root = el(phase ? 'details' : 'article'), heading = el(phase ? 'summary' : 'header')
          const title = el('strong'), meta = el('small'), badges = el('span'), outcome = el('p'), boundary = el('div'), refs = el('nav'), children = el('div')
          root.dataset.nodeId = n.id; children.className = 'intent-children'
          heading.append(title, meta, badges); root.append(heading, outcome, boundary, refs, children)
          entry = { root, heading, title, meta, badges, outcome, boundary, refs, children, phase, signature: null }
          if (phase) heading.addEventListener('click', () => this.touched.add(n.id))
          this.entries.set(n.id, entry)
        }
        const changes = diff.filter(d => d.node_id === n.id), bounds = markers.filter(b => b.node_id === n.id)
        const signature = JSON.stringify([n, changes, bounds])
        if (entry.signature !== signature) {
          entry.signature = signature
          entry.title.textContent = n.title || n.id
          entry.meta.textContent = ' · ' + (states[n.status] || n.status || '') + ' · ' + (n.stability === 'settled' ? '稳定' : '暂定')
          entry.outcome.textContent = n.outcome_line || ''
          entry.badges.replaceChildren()
          for (const kind of new Set(changes.map(d => d.kind))) { const b = el('span', labels[kind] || kind); b.className = 'change-badge'; entry.badges.append(b) }
          entry.root.classList.toggle('changed', changes.length > 0)
          entry.boundary.replaceChildren()
          for (const b of bounds) {
            if (b.authority !== 'advisory_only_not_tool_gate') continue
            const badge = el('p', '📍 ' + b.label + ' · ' + b.advisory_note); badge.className = 'boundary-badge'; entry.boundary.append(badge)
          }
          entry.refs.replaceChildren()
          if (this.onEvidence) for (const ref of n.refs || []) { const b = el('button', ref); b.addEventListener('click', () => this.onEvidence(ref)); entry.refs.append(b) }
        }
        if (entry.phase) {
          if (this.touched.has(n.id)) entry.root.open = this.openState.get(namespace + ':' + n.id) ?? entry.root.open
          else if (this.openState.has(namespace + ':' + n.id)) { entry.root.open = this.openState.get(namespace + ':' + n.id); this.touched.add(n.id) }
          else entry.root.open = active.has(n.id) || n.stability !== 'settled'
          const attempts = nodes.filter(x => x.parent_id === n.id && x.kind === 'attempt').length
          entry.heading.dataset.attempts = String(attempts)
          entry.meta.textContent = ' · ' + (states[n.status] || n.status || '') + ' · ' + (n.stability === 'settled' ? '稳定' : '暂定') + ' · ' + attempts + ' 个可见尝试'
        }
      }
      const place = (parentId, container) => {
        let index = 0
        for (const n of nodes.filter(n => (n.parent_id ?? null) === parentId)) {
          const e = this.entries.get(n.id)
          if (container.children[index] !== e.root) container.insertBefore(e.root, container.children[index] || null)
          index++; place(n.id, e.children)
        }
      }
      place(null, this.container)
      if (typeof scope.scrollTo === 'function') scope.scrollTo(left, top)
      return true
    }
  }
  function transitions(container, tree) {
    container.replaceChildren()
    const names = new Map((tree?.nodes || []).map(n => [n.id, n.title]))
    for (const edge of tree?.transitions || []) container.append(el('p', (names.get(edge.from_id) || edge.from_id) + ' → ' + (names.get(edge.to_id) || edge.to_id) + '：' + edge.reason))
  }
  scope.HumanloopView = { IntentView, eligible, transitions, assessmentLabel }
})(globalThis)
