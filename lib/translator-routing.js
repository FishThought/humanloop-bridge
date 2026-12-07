// Pure projection matching translator/compiler.py; no runtime or model access.
export function routingBinding(packet, hash) {
  const refs = v => {
    const result = new Set()
    const visit = x => {
      if (Array.isArray(x)) return x.forEach(visit)
      if (!x || typeof x !== 'object') return
      for (const [k, value] of Object.entries(x)) {
        if (['source_refs', 'call_context_refs', 'refs', 'evidence_refs'].includes(k)) for (const r of value) result.add(r)
        visit(value)
      }
    }
    visit(v); return [...result].sort()
  }
  const groups = {}, supports = {}, selfReports = [], targets = {}
  packet.delta_blocks.forEach((b, i) => {
    const key = 'G' + (i + 1), tool = new Set(refs(b.result_excerpts || []))
    for (const a of b.actions || []) {
      const state = typeof a.execution === 'object' ? a.execution?.state : a.execution
      if (state && state !== 'pending_result') for (const r of a.source_refs || []) if (r.startsWith('E' + a.seq + ':')) tool.add(r)
    }
    groups[key] = { delta_key: b.delta_key, coverage_refs: refs(b) }
    const categories = { tool: [...tool].sort(), diff: refs(b.changes || []), report: refs([b.decision_cues || [], b.todo_delta || []]) }
    for (const [cat, rr] of Object.entries(categories)) if (rr.length) supports[key + '.' + cat] = rr
    if ((b.decision_cues || []).some(c => ['recorded_reasoning', 'model_text'].includes(c.basis))) selfReports.push(key + '.report')
  })
  packet.tree.nodes.forEach((n, i) => { targets['S' + (i + 1)] = n.id })
  const mapping = { groups, supports, targets, self_reports: selfReports.sort() }
  return { mapping, mapping_hash: hash(mapping) }
}

export function routingView(packet, binding) {
  const strip = v => Array.isArray(v) ? v.map(strip) : v && typeof v === 'object'
    ? Object.fromEntries(Object.entries(v).filter(([k]) => !['source_refs', 'call_context_refs', 'refs', 'evidence_refs', 'delta_key', 'owned_event_ids', 'action_id'].includes(k)).map(([k, x]) => [k, strip(x)])) : v
  const ids = Object.fromEntries(Object.entries(binding.mapping.targets).map(([s, id]) => [id, s]))
  const settled = n => n.stability === 'settled' || (n.kind === 'phase' ? ['completed', 'abandoned'].includes(n.status) : n.kind === 'attempt' ? ['advanced', 'switched', 'blocked', 'abandoned'].includes(n.status) : n.status === 'completed')
  return {
    task: strip(packet.task),
    groups: packet.delta_blocks.map((b, i) => { const g = 'G' + (i + 1); return { ...strip(b), id: g, supports: Object.keys(binding.mapping.supports).filter(h => h.startsWith(g + '.')) } }),
    tree: { nodes: packet.tree.nodes.map(n => ({ slot: ids[n.id], kind: n.kind, parent: ids[n.parent_id] ?? null, title: n.title, status: n.status, writable: packet.tree.editable_node_ids.includes(n.id) && !settled(n) && !n.archived, stability: n.stability || 'tentative' })), active_path: packet.tree.active_path.filter(x => x in ids).map(x => ids[x]) },
    memory: strip(packet.memory), pending: strip(packet.carry.pending_calls), scope: strip(packet.scope),
  }
}
