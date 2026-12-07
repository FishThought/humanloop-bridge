;(function (scope) {
  'use strict'
  const token = location.hash.slice(1)
  history.replaceState(null, '', location.pathname)
  const node = id => document.getElementById(id)
  async function api(path, body) {
    const r = await fetch(path, { method: body ? 'POST' : 'GET', headers: { Authorization: 'Bearer ' + token, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined })
    const j = await r.json()
    if (!r.ok) throw Error(j.error)
    return j
  }
  const view = new HumanloopView.IntentView(node('tree'), async ref => {
    try { node('evidence').textContent = JSON.stringify(await api('/api/evidence?ref=' + encodeURIComponent(ref)), null, 2) }
    catch (e) { node('evidence').textContent = e.message }
  })
  let refreshing = false, lastRenderKey = null, lastSnapshot = null, lastGeneration = null, lastCommitted = null
  async function refresh() {
    if (refreshing) return
    refreshing = true
    try {
      const s = await api('/api/state')
      const assessment = HumanloopView.assessmentLabel(s.alignment_check)
      const renderKey = JSON.stringify([s.semantic_committed_seq, s.state, s.raw_seen_seq, s.static_visible_seq, s.sensitivity, s.error, s.replay_generation, s.tree?.version, assessment])
      if (renderKey !== lastRenderKey) {
        node('status').textContent = '树定格 seq ' + s.semantic_committed_seq + ' · ' + s.state + ' · 原始 ' + s.raw_seen_seq + ' / 静态 ' + s.static_visible_seq + ' · 待翻译 +' + s.pending_events + ' 事件；工作流未暂停' + (assessment ? ' · ' + assessment : '') + (s.error ? ' · ' + s.error : '')
        node('sensitivity').value = s.sensitivity
        lastRenderKey = renderKey
      }
      const snapshot = JSON.stringify([s.replay_generation, s.semantic_committed_seq, s.tree?.version])
      if (snapshot !== lastSnapshot) {
        view.render(s.tree, s.batch_diff, s.boundary_markers, snapshot, 'observer')
        node('caption').textContent = s.tree?.now_caption || '等待第一批语义提交'
        HumanloopView.transitions(node('transitions'), s.tree)
        if (lastGeneration !== s.replay_generation || s.semantic_committed_seq < lastCommitted) {
          node('evidence').textContent = ''
          node('archiveText').textContent = ''
        }
        lastGeneration = s.replay_generation; lastCommitted = s.semantic_committed_seq
        lastSnapshot = snapshot
      }
      node('notice').textContent = s.notice ? JSON.stringify(s.notice, null, 2) : '当前无须打扰'
    } catch (e) { node('status').textContent = e.message }
    finally { refreshing = false }
  }
  for (const b of document.querySelectorAll('[data-action]')) b.onclick = async () => {
    try { await api('/api/action', { action: b.dataset.action, seq: Number(node('seq').value) }); await refresh() }
    catch (e) { node('status').textContent = e.message }
  }
  node('sensitivity').onchange = async e => { await api('/api/action', { action: 'sensitivity', value: e.target.value }); await refresh() }
  node('archive').ontoggle = async e => {
    if (e.target.open) { try { node('archiveText').textContent = JSON.stringify(await api('/api/archive'), null, 2) } catch (error) { node('archiveText').textContent = error.message } }
  }
  scope.HumanloopObserver = { refresh, view }
  refresh(); setInterval(refresh, 1000)
})(globalThis)
