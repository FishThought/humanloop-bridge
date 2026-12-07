/* Reader state belongs to this tab; no view gesture invokes a model or tool. */
;(function (scope) {
  'use strict'
  const $ = id => document.getElementById(id)
  const loadedReaderBuild = document.querySelector('meta[name=humanloop-reader-build]')?.content
  const trustedSource = new URLSearchParams(location.search).get('source')
  const routedHash = /^#(?:view|goal)=/.test(location.hash)
  let token = routedHash ? '' : location.hash.slice(1)
  // Per-tab storage survives reload without placing the bearer in URLs or localStorage.
  try {
    if (token) sessionStorage.setItem('humanloop.reader.token', token)
    else token = (trustedSource ? localStorage.getItem('hlb_token') : sessionStorage.getItem('humanloop.reader.token')) || ''
  } catch {}
  if (!routedHash) history.replaceState(null, '', location.pathname + (location.search || ''))
  const state = { latest: null, displayed: null, projection: null, locked: false, lockReason: '', followActive: false, readOnly: false,
    focus: null, selected: null, offset: 0, known: new Map(), nextBefore: null, highlight: new Set(),
    viewportStates: new Map(), risks: new Map(), acknowledgedRisks: new Set(), riskCursor: 0, serial: 0, evidenceSerial: 0, loading: false, polling: false, scale: 1, rail: false,
    panelSerial: 0, usageSerial: 0, badgeSerial: 0, anchorSerial: 0, pollCount: 0, selectedAnchor: null, brief: null }
  const kinds = { phase: '阶段', attempt: '尝试', cluster: '行动簇', evidence: '原始证据', capsule: '归档', view_root: '总览' }
  const statuses = { active: '进行中', in_progress: '进行中', completed: '执行结束', blocked: '受阻', partial: '部分推进', switched: '已换路', abandoned: '已放弃', advanced: '已推进', paused: '已暂停', observed: '已记录', observing: '只读观察', folded: '折叠' }
  function element(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e }
  function message(text) { $('reader-message').textContent = text }
  async function api(path, body) {
    if (trustedSource) {
      if (!/^[A-Za-z0-9_-]{1,80}$/.test(trustedSource)) throw Error('invalid_trusted_source_id')
      if ((body && !/^\/api\/reader\/(?:explanations\/(context|jobs|cancel)|study\/(sessions|predict|reveal|jobs|cancel|delete))$/.test(path)) || !path.startsWith('/api/reader/')) throw Error('受信源为只读镜像；请到原阅读台保存书签或控制翻译。')
      path = '/api/readers/' + trustedSource + path.slice('/api/reader'.length)
    }
    const response = await fetch(path, { method: body ? 'POST' : 'GET', headers: { Authorization: 'Bearer ' + token, ...(body ? { 'Content-Type': 'application/json' } : {}) }, body: body ? JSON.stringify(body) : undefined, cache: 'no-store' })
    const value = await response.json()
    if (!response.ok) { const error = Error(value.error || 'request_failed'); error.code = value.error; throw error }
    return value
  }
  const key = () => state.displayed ? state.displayed.scope_id + ':' + (state.focus || 'ROOT') : 'initial'
  function saveViewport() { if (state.displayed) state.viewportStates.set(key(), canvas.state()) }
  function autoLock(reason) {
    if (!state.displayed) return
    state.serial++ // invalidate an automatic refresh already in flight
    state.loading = false
    if (!state.locked) {
      state.locked = true; state.lockReason = reason; state.followActive = false; $('follow-active').checked = false
      message('已为你定格在 v' + state.displayed.identity.tree_version + '，方便' + reason + '；后台翻译状态不变。')
    }
    updateStatus()
  }
  function updateStatus() {
    if (!state.displayed) return
    const d = state.displayed, l = state.latest
    const count = l && l.scope_id === d.scope_id ? Math.max(0, l.ordinal - d.ordinal) : 0
    $('view-status').textContent = (state.locked ? '已锁定阅读' : '实时阅读') + ' v' + d.identity.tree_version + ' · seq ' + d.identity.semantic_seq +
      (l ? ' · 后台已到 v' + l.identity.tree_version + '（+' + count + ' 批提交）' : '')
    $('view-lock').textContent = state.locked ? '解除锁屏并看最新' : '锁屏阅读'
    $('view-latest').disabled = !l || state.loading
    if (state.readOnly) $('translation-state').textContent = '历史只读回放 · 已定格至 seq ' + d.identity.semantic_seq + '（不会自动生长）'
  }
  function tone(n) {
    if (n.status === 'blocked' || n.status === 'abandoned') return 'evidence-blocked'
    return ['native_tool_result', 'native_diff'].includes(n.outcome_basis) ? 'evidence-native' : 'evidence-unverified'
  }
  function actOn(n) {
    if (n.kind === 'capsule') { autoLock('翻阅折叠历史'); load(state.displayed, state.focus, { explicit: true, offset: n.next_offset }); return }
    autoLock(n.kind === 'evidence' ? '阅读原始证据' : '阅读节点详情')
    state.selected = n.id; canvas.select(n.id); state.highlight.delete(n.id); applyHighlights()
    $('pin-anchor').disabled = !!n.view_only || !!trustedSource
    $('selected-title').textContent = n.title
    $('selected-outcome').textContent = n.outcome_line || '目的未记录'
    $('selected-basis').textContent = (statuses[n.status] || n.status || '待查') + ' · ' + (n.outcome_basis || '仅证据投影') + ' · 定稿不等于验收'
    $('evidence-links').replaceChildren(); clearEvidence()
    for (const ref of n.refs || []) {
      const b = element('button', ref); b.onclick = () => evidence(ref); $('evidence-links').append(b)
    }
    if (n.kind === 'evidence' && n.refs?.length) evidence(n.refs[0])
  }
  function focusNode(id) {
    step4?.setView('tree')
    autoLock('聚焦子树'); saveViewport(); return load(state.displayed, id, { explicit: true, offset: 0 })
  }
  function drillInfo(n) {
    return state.projection?.storyline?.drill_counts[n.id] || { expandable_count: 0, expansion_unit: '子节点' }
  }
  function addDrillControls(container, n) {
    const info = drillInfo(n)
    if (n.view_only || !info.expandable_count) return
    const hint = element('small', '含 ' + info.expandable_count + ' 个子步骤 · 双击进入（' + info.expansion_unit + '）', 'reader-drill-hint')
    const button = element('button', '钻入 →', 'reader-drill')
    button.setAttribute('aria-label', '钻入 ' + n.title)
    button.onclick = event => { event.stopPropagation(); focusNode(n.id) }
    container.append(hint, button)
  }
  function renderCard(n) {
    const card = HumanLoopNode.render({ id: n.id, kind: 'route', title: n.title, badge: kinds[n.kind] || n.kind,
      stepStatus: n.status, summary: n.outcome_line || '', active: state.projection?.active_path?.includes(n.id),
      footerLeft: n.view_only ? '仅视图 · 不创建意图' : n.stability === 'settled' ? '语义已定稿 · 非验收' : '语义暂定',
      footerRight: n.outcome_basis === 'model_self_report' ? '仅自述' : n.outcome_basis === 'matched_verification' ? '验证主张 · 见证据' : '证据可下钻' },
    { select: () => actOn(n), focus: () => n.view_only ? actOn(n) : focusNode(n.id), trace: () => actOn(n), branch: () => {} })
    card.classList.add(tone(n))
    const status = card.querySelector('.card-flow-state'); if (status) { status.className = 'card-flow-state'; status.textContent = statuses[n.status] || n.status || '待查' }
    const branch = [...card.querySelectorAll('.node-command')].find(b => b.getAttribute('aria-label') === '从此存档开分支'); branch?.remove()
    addDrillControls(card, n)
    card.ondblclick = () => n.view_only ? actOn(n) : focusNode(n.id)
    return card
  }
  const canvas = CardCanvas.mount({ viewport: $('viewport'), world: $('world'), minimap: $('minimap'), zoomLabel: $('zoom-label'),
    renderNode: renderCard, onSelect: id => { const n = state.projection?.nodes.find(n => n.id === id); if (n) actOn(n) },
    onInteraction: () => autoLock('平移缩放画布'), onViewChange: () => { state.scale = canvas.state().scale; saveViewport() }, edgeLabels: true,
    layout: (nodes, edges) => {
      const layout = TraceCanvas.layout(nodes, edges)
      for (const p of layout.positions.values()) { p.w = 260; p.h = 132; p.y *= 1.1 }
      return layout
    },
    palette: { miniEdge: '#b4c9bd', miniSelected: '#1f6f54', miniNode: '#d9e8df', miniViewport: '#1f6f5418', miniBorder: '#1f6f54', arrow: '#9aafa2', edge: '#8ca598', highlight: '#147961' } })
  function applyHighlights() {
    for (const item of $('world').querySelectorAll('[data-card-id]')) item.classList.toggle('catchup-highlight', state.highlight.has(item.dataset.cardId))
    for (const item of $('rail').querySelectorAll('[data-node-id]')) item.classList.toggle('catchup-highlight', state.highlight.has(item.dataset.nodeId))
  }
  function renderRail() {
    $('rail').replaceChildren()
    for (const n of state.projection.nodes) {
      const row = element('article', undefined, 'rail-card ' + tone(n)); row.dataset.nodeId = n.id
      row.style.marginLeft = (n.display_parent_id ? n.display_parent_id === state.projection.nodes[0].id ? 22 : 36 : 6) + 'px'
      const b = element('button', n.title + ' · ' + (statuses[n.status] || '待查')); b.onclick = () => actOn(n)
      const detail = element('small', n.outcome_line || '目的未记录'), actions = element('div', undefined, 'rail-actions')
      if (!n.view_only) { const focus = element('button', '聚焦'); focus.onclick = () => focusNode(n.id); actions.append(focus) }
      addDrillControls(actions, n)
      row.ondblclick = () => !n.view_only && drillInfo(n).expandable_count ? focusNode(n.id) : actOn(n)
      row.append(b, detail, actions); $('rail').append(row)
    }
  }
  function responsive() {
    const narrow = $('reader-workspace').querySelector('.board').clientWidth < 600
    state.rail = narrow; $('viewport').hidden = narrow; $('rail').hidden = !narrow
    if (!narrow) canvas.resize()
  }
  function fitForReading() {
    canvas.fit()
    // A small overview is available via Fit; automatic focusing must stay legible.
    if (canvas.state().scale < .85) {
      canvas.zoom(.85)
      canvas.focus(state.projection.nodes[0].id, true)
    }
  }
  async function locateStoryNode(row, snapshotId) {
    if (state.displayed?.snapshot_id !== snapshotId) return
    autoLock('定位主线路线')
    const meta = state.displayed
    await load(meta, row.parent_id || null, { explicit: true })
    if (state.displayed?.snapshot_id !== snapshotId) return
    let n = state.projection.nodes.find(n => n.id === row.node_id)
    if (!n) {
      await load(meta, row.node_id, { explicit: true })
      if (state.displayed?.snapshot_id !== snapshotId) return
      n = state.projection.nodes.find(n => n.id === row.node_id)
    }
    if (n) { actOn(n); canvas.focus(n.id, true); $('reader-workspace').scrollIntoView({ block: 'nearest' }) }
  }
  function renderStoryline(story) {
    if (story.display_snapshot_id !== state.displayed.snapshot_id) throw Error('storyline_snapshot_mismatch')
    const content = $('storyline-content'), id = story.display_snapshot_id
    content.replaceChildren(); content.dataset.snapshotId = id
    $('storyline-version').textContent = '所读 v' + story.tree_version + ' · seq ' + story.through_seq + ' · 0 Token'
    const section = (title, cls) => { const node = element('section', undefined, cls); node.append(element('h3', title)); content.append(node); return node }
    section('1. 总目标', 'story-goal').append(element('p', story.goal.text))
    const routes = section('2. 路线演进', 'story-routes')
    if (!story.routes.length) routes.append(element('p', '当前快照尚无路线记录。'))
    for (const row of story.routes) {
      const item = element('article', undefined, 'story-route'); item.dataset.nodeId = row.node_id
      item.append(element('strong', row.ordinal + '. ' + row.title))
      const tags = element('p', undefined, 'story-tags')
      tags.append(element('span', row.execution_label), element('span', row.evidence_label))
      item.append(tags, element('p', row.outcome_line, 'story-detail'))
      for (const edge of row.switch_reasons) item.append(element('p', '换路原因：从「' + edge.from_title + '」转来 · ' + edge.reason + (edge.reason_basis === 'model_self_report' ? '（Agent 自述）' : '（已记录线索，非验收）'), 'story-switch'))
      item.append(element('small', row.earliest_evidence_seq === null ? '时间未记录 · 按树顺序保留' : '最早保留证据 seq ' + row.earliest_evidence_seq + '（非精确创建时刻）'))
      const actions = element('div', undefined, 'story-actions')
      const drill = element('button', '钻入查看 ' + row.step_count + ' 步')
      drill.setAttribute('aria-label', '钻入查看 ' + row.title + ' · ' + row.step_count + ' 步')
      drill.onclick = () => { if (state.displayed?.snapshot_id === id) focusNode(row.node_id) }
      const locate = element('button', '定位'); locate.setAttribute('aria-label', '定位 ' + row.title)
      locate.onclick = () => locateStoryNode(row, id)
      actions.append(drill, locate); item.append(actions); routes.append(item)
    }
    const blockers = section('3. 当前卡点', 'story-blockers'), b = story.blockers
    blockers.append(element('p', b.active_title + (b.active_outcome ? ' · ' + b.active_outcome : '')))
    blockers.append(element('p', b.unresolved_count ? '所读快照有 ' + b.unresolved_count + ' 条未解观察，其中 ' + b.related_count + ' 条引用关联当前末梢；未解观察不等于整个任务失败。' : b.label))
    if (b.unresolved_count && !b.related_count) blockers.append(element('small', '以下为快照背景观察，未确认是当前任务卡点。'))
    for (const issue of b.recent) blockers.append(element('p', 'seq ' + issue.seq + ' · ' + (issue.http.length ? 'HTTP ' + issue.http.join(' / ') : issue.diagnostic || '诊断未记录'), 'story-issue'))
    if (b.omitted_count) blockers.append(element('small', '另有 ' + b.omitted_count + ' 条未展开；完整观察保留在右侧「产物／未验改动／错误／死路」。'))
    const check = section('4. 实证与自述核对', 'story-verification'), v = story.verification
    check.append(element('p', (v.contract_origin === 'experiment_counterfactual' ? '实验反事实合同 · ' : '') + (v.criteria_status === 'confirmed' ? '合同实证 ' + v.verified + '/' + v.total + ' 项' : '未设已确认验收标准')))
    for (const c of v.criteria) check.append(element('p', (c.state === 'verified' ? '已实证：' : c.state === 'expired' ? '验证过期：' : '尚未实证：') + c.text))
    check.append(element('p', '仅自述／依据未明／未获核验的节点 ' + story.unverified_claims.length + ' 个 · 未验改动 ' + story.unverified_change_count + ' 项'))
    if (story.active_unverified_claim) check.append(element('p', '当前末梢仅有自述或未明依据：' + story.active_unverified_claim.outcome_line))
    check.append(element('small', story.disclaimer))
  }
  function renderProjection() {
    const p = state.projection
    renderStoryline(p.storyline)
    $('caption').textContent = p.now_caption || '尚无语义提交'
    $('focus-label').textContent = p.breadcrumbs.at(-1).title
    $('projection-status').textContent = p.nodes.length + '/9 张可见卡片' + (p.omitted ? ' · 另有 ' + p.omitted + ' 项折叠' : '')
    $('breadcrumbs').replaceChildren()
    for (const crumb of p.breadcrumbs) { const b = element('button', crumb.title); b.onclick = () => focusNode(crumb.node_id); $('breadcrumbs').append(b) }
    $('crossings').replaceChildren()
    for (const e of p.edges.filter(e => e.relation === 'switch')) $('crossings').append(element('span', '换路：' + e.label))
    for (const e of p.crossing_transitions) { const b = element('button', (e.direction === 'in' ? '← 换路自 ' : '换路至 → ') + e.external_node_id + '：' + e.reason); b.onclick = () => focusNode(e.external_node_id); $('crossings').append(b) }
    $('child-links').replaceChildren()
    for (const child of p.direct_children) { const b = element('button', child.title); b.onclick = () => focusNode(child.node_id); $('child-links').append(b) }
    if (p.next_children_offset !== null) { const b = element('button', '更多同级子节点'); b.onclick = () => { autoLock('翻阅子节点'); load(state.displayed, state.focus, { explicit: true, offset: p.next_children_offset }) }; $('child-links').append(b) }
    // Explicit links avoid the canvas's legacy automatic adjacent-card sequence.
    const saved = state.viewportStates.get(key())
    canvas.setGraph(p.nodes, p.edges, state.selected)
    if (saved) canvas.restore(saved); else fitForReading()
    renderRail(); responsive(); applyHighlights(); updateStatus()
    refreshPanels(); refreshBadges()
    step4?.load(state.displayed)
    explainer?.sync(); study?.sync()
  }
  function clearEvidence() {
    state.evidenceSerial++; state.evidence = null; $('evidence-drawer').hidden = true; $('evidence-text').textContent = ''; $('more-evidence').hidden = true
    const n = state.projection?.nodes.find(n => n.id === state.selected)
    $('evidence-empty').hidden = false
    $('evidence-empty').textContent = !n ? '先在树中单击任意卡片查看详情' : n.refs?.length ? '点击上方任一证据编号标签（如 E2450:1）加载原始记录' : '当前节点未记录可用证据编号；不会补造原始记录。'
    explainer?.sync()
  }
  function clearSnapshotPanels() {
    $('brief-index').replaceChildren(); $('brief-index-records').textContent = ''
    for (const id of ['situation-direction', 'situation-plan', 'situation-acceptance', 'situation-quality', 'fact-cards', 'anchor-list', 'metrics-text', 'search-results', 'brief-text']) $(id).replaceChildren()
    $('situation-quality').textContent = '正在读取所选版本事实；不沿用其他版本。'
    $('usage-historical').textContent = '所读版本账单加载中'; $('usage-current').textContent = ''
    state.panelSerial++; state.usageSerial++; state.selectedAnchor = null; state.brief = null
    $('make-brief').disabled = true; $('download-brief').disabled = true
  }
  async function evidence(ref, append = false) {
    autoLock('阅读原始证据'); const serial = ++state.evidenceSerial, displayed = state.displayed.snapshot_id
    const offset = append && state.evidence?.ref === ref ? state.evidence.next_offset : 0
    try {
      const result = await api('/api/reader/evidence?' + new URLSearchParams({ id: displayed, ref, offset: offset || 0 }))
      if (serial !== state.evidenceSerial || state.displayed.snapshot_id !== displayed) return
      state.evidence = result; $('evidence-drawer').hidden = false
      explainer?.sync()
      $('evidence-empty').hidden = true
      $('evidence-label').textContent = '当前所读 v' + state.displayed.identity.tree_version + ' · ' + ref + ' · 私有原文（未经脱敏，不用于分享）'
      if ($('evidence-guide')) $('evidence-guide').textContent = result.guide?.text || '原始记录，需结合上下文阅读。'
      $('evidence-text').textContent = (append ? $('evidence-text').textContent : '') + result.raw_json_chunk
      $('more-evidence').hidden = result.next_offset === null
    } catch (error) { if (serial === state.evidenceSerial) message(error.message.includes('evidence_source_unavailable') ? '此受信源仅有语义快照，未挂载原始录像；请到原录像台读取原文，系统不会猜测文件路径。' : '原文读取未完成：' + error.message) }
  }
  async function load(meta, focus = state.focus, options = {}) {
    if (!meta) return
    const serial = ++state.serial, previous = state.displayed, ancestors = state.projection?.breadcrumbs.map(c => c.node_id).reverse() || [null]
    state.loading = true; updateStatus()
    try {
      let projection, target = focus
      const candidates = [...new Set([target, ...ancestors, null])]
      for (target of candidates) {
        try { projection = await api('/api/reader/snapshot?' + new URLSearchParams({ id: meta.snapshot_id, ...(target ? { focus: target } : {}), offset: options.offset || 0 })); break }
        catch (error) { if (error.code !== 'focus_not_in_snapshot') throw error }
      }
      if (!projection || serial !== state.serial || !options.explicit && state.locked) return
      if (projection.storyline?.display_snapshot_id !== projection.snapshot_id) throw Error('storyline_snapshot_mismatch')
      let changes = [], changedAncestors = []
      if (previous && previous.scope_id === meta.scope_id && previous.ordinal <= meta.ordinal && previous.snapshot_id !== meta.snapshot_id) {
        const diff = await api('/api/reader/diff?' + new URLSearchParams({ from: previous.snapshot_id, to: meta.snapshot_id }))
        changes = diff.changes
        const badges = await api('/api/reader/badges?' + new URLSearchParams({
          id: meta.snapshot_id, from: previous.snapshot_id,
          visible: projection.nodes.map(n => n.id).join(',') }))
        changedAncestors = badges.badges.map(b => b.node_id)
      }
      if (serial !== state.serial || !options.explicit && state.locked) return
      saveViewport(); clearEvidence()
      if (previous?.snapshot_id !== projection.snapshot_id) clearSnapshotPanels()
      state.displayed = projection.metadata; state.projection = projection; state.focus = projection.focus_root_id; state.offset = options.offset || 0
      state.panelSerial++; state.selectedAnchor = null; state.brief = null; $('make-brief').disabled = true; $('download-brief').disabled = true; $('brief-text').textContent = ''; $('brief-index').replaceChildren(); $('brief-index-records').textContent = ''; $('pin-anchor').disabled = !!trustedSource || !state.selected || state.selected.startsWith('view:')
      state.selected = null
      $('pin-anchor').disabled = !!trustedSource || !state.selected || state.selected.startsWith('view:')
      $('selected-title').textContent = '先在树中单击任意卡片查看详情'; $('selected-outcome').textContent = ''; $('selected-basis').textContent = ''; $('evidence-links').replaceChildren(); clearEvidence()
      state.highlight = new Set([...changes.filter(x => x.kind !== 'removed').map(x => x.node_id), ...changedAncestors])
      if (options.unlock) { state.locked = false; state.lockReason = '' }
      state.known.set(meta.snapshot_id, projection.metadata)
      renderProjection(); updatePicker()
      if (projection.focus_root_id !== focus) message('该时间点原聚焦节点不存在，已退回最近可用上级视图。')
      else if (options.explicit && state.locked) message('已定格阅读 v' + meta.identity.tree_version + '；后台翻译状态不变。')
      else if (changes.length) message('已追赶至完整新快照；本次新增/变更节点短暂虚线高亮，视角尽量保持。')
      const shown = projection.snapshot_id
      setTimeout(() => { if (state.displayed?.snapshot_id === shown) { state.highlight.clear(); applyHighlights() } }, 7000)
    } catch (error) { if (serial === state.serial) message('快照读取未完成：' + error.message + '；保留当前阅读内容。') }
    finally { if (serial === state.serial) { state.loading = false; updateStatus() } }
  }
  function updatePicker() {
    const picker = $('snapshot-picker'), current = state.displayed?.snapshot_id
    picker.replaceChildren()
    for (const item of [...state.known.values()].filter(x => x.scope_id === state.latest?.scope_id).sort((a, b) => b.ordinal - a.ordinal)) {
      const option = element('option', 'v' + item.identity.tree_version + ' · seq ' + item.identity.semantic_seq); option.value = item.snapshot_id; picker.append(option)
    }
    picker.value = current || ''; $('older-versions').disabled = state.nextBefore === null
  }
  async function versions(older = false) {
    if (!state.latest) return
    const scopeId = state.latest.scope_id
    const page = await api('/api/reader/snapshots?' + new URLSearchParams(older && state.nextBefore !== null ? { before: state.nextBefore } : {}))
    if (state.latest.scope_id !== scopeId) return
    for (const item of page.items) state.known.set(item.snapshot_id, item)
    state.nextBefore = page.next_before; updatePicker()
  }
  async function refresh() {
    if (state.polling) return
    state.polling = true
    try {
      const latest = await api('/api/reader/state?' + new URLSearchParams({ risk_after: state.riskCursor, risk_scope: state.latest?.scope_id || '' })), changed = state.latest?.snapshot_id !== latest.latest.snapshot_id
      if (latest.build?.reader_schema !== 'humanloop.reader-api/v1' || loadedReaderBuild !== latest.build.fingerprints.reader) throw Error('阅读台版本不匹配，请从新启动链接重新打开')
      $('reader-build').textContent = '进程 ' + latest.build.pid + ' · reader ' + (latest.build.fingerprints.reader || 'unavailable').slice(0, 12)
      const scopeChanged = state.latest && state.latest.scope_id !== latest.latest.scope_id
      state.latest = latest.latest
      state.readOnly = latest.read_only
      $('translation-state').textContent = latest.read_only ? '已录制树 · 无模型调用' : '后台翻译：' + latest.state
      $('queue-status').textContent = '原始 ' + latest.raw_seen_seq + ' / 静态 ' + latest.static_visible_seq + ' · 待译 ' + latest.pending_events + ' 事件 · 工作 Agent 未暂停'
      if (latest.reader_warnings?.length) $('queue-status').textContent += ' · 本地派生视图告警 ' + latest.reader_warnings.length
      $('reader-source').textContent = '已提交到 seq ' + latest.semantic_committed_seq + (latest.read_only ? '（非全 Turn 验收）' : '')
      if (latest.raw_evidence_available === false) $('reader-source').textContent += ' · 快照镜像（原文在原录像台）'
      for (const b of document.querySelectorAll('[data-action]')) b.disabled = latest.read_only
      if (scopeChanged) { state.serial++; state.known.clear(); state.risks.clear(); state.acknowledgedRisks.clear(); clearEvidence(); clearSnapshotPanels(); message('回放代际或路线已变化，旧代际请求和证据已作废。') }
      state.riskCursor = latest.risk_feed.cursor
      for (const item of latest.risk_feed.items) if (!state.acknowledgedRisks.has(item.metadata.snapshot_id)) state.risks.set(item.metadata.snapshot_id, item)
      if (latest.latest_risk && !state.acknowledgedRisks.has(latest.latest.snapshot_id)) state.risks.set(latest.latest.snapshot_id, { metadata: latest.latest, risk: latest.latest_risk })
      $('risk-banner').replaceChildren(); $('risk-banner').hidden = !state.risks.size && !latest.error
      for (const [id, item] of state.risks) {
        const text = element('p', '后台 v' + item.metadata.identity.tree_version + ' 提示（独立于当前阅读快照）：' + (item.risk.verdict || '待评估') + ' · ' + (item.risk.findings || []).map(f => f.kind).join(' / ') + ' · ' + item.risk.expected_vs_actual + ' · 仅观察提示，不拦截工具。')
        const ack = element('button', '已读此提示'); ack.onclick = () => { state.acknowledgedRisks.add(id); state.risks.delete(id); text.remove(); ack.remove(); $('risk-banner').hidden = !state.risks.size && !latest.error }
        $('risk-banner').append(text, ack)
      }
      if (latest.error) $('risk-banner').append(element('p', '后台异常：' + latest.error))
      if (changed) await versions()
      const incompatible = state.displayed && state.displayed.scope_id !== latest.latest.scope_id
      const newerForView = state.displayed?.snapshot_id !== latest.latest.snapshot_id
      if (!state.displayed || incompatible || !state.locked && newerForView && !state.loading) {
        const focus = state.followActive ? latest.active_path[1] || latest.active_path[0] || null : state.focus
        await load(latest.latest, focus, { explicit: !!incompatible })
      }
      updateStatus()
      if (changed) refreshBadges()
      if (++state.pollCount % 5 === 0) refreshUsage()
    } catch (error) { message('后台状态暂不可用：' + error.message + '；保留当前阅读快照。') }
    finally { state.polling = false }
  }
  $('view-lock').onclick = () => state.locked ? load(state.latest, state.focus, { explicit: true, unlock: true }) : autoLock('锁屏阅读')
  $('view-latest').onclick = () => load(state.latest, state.focus, { explicit: true, unlock: true })
  $('jump-active').onclick = () => { const path = state.projection?.active_path || []; load(state.displayed, path[1] || path[0] || null, { explicit: true }) }
  $('follow-active').onchange = async e => {
    state.followActive = e.target.checked
    if (state.followActive) { const latest = await api('/api/reader/state'); state.latest = latest.latest; load(latest.latest, latest.active_path[1] || latest.active_path[0] || null, { explicit: true, unlock: true }) }
  }
  $('snapshot-picker').onchange = e => { autoLock('阅读历史版本'); load(state.known.get(e.target.value), state.focus, { explicit: true }) }
  $('older-versions').onclick = () => versions(true).catch(e => message(e.message))
  $('close-drawer').onclick = clearEvidence
  $('more-evidence').onclick = () => state.evidence && evidence(state.evidence.ref, true)
  $('fit-canvas').onclick = () => { autoLock('调整画布'); canvas.fit() }
  $('zoom-in').onclick = () => { autoLock('缩放画布'); canvas.zoom(canvas.state().scale * 1.2) }
  $('zoom-out').onclick = () => { autoLock('缩放画布'); canvas.zoom(canvas.state().scale / 1.2) }
  function numberLabel(entry) { return entry.missing_jobs ? (entry.reported_subtotal ? entry.reported_subtotal.toLocaleString() + '（另有缺失）' : '未单报/缺失') : entry.reported_subtotal.toLocaleString() }
  function usageLine(summary) {
    const t = summary.totals
    return '输入 ' + numberLabel(t.input_tokens) + '（缓存 ' + numberLabel(t.cache_read_tokens) + '） · 输出 ' + numberLabel(t.output_tokens) + ' · 思考 ' + numberLabel(t.reasoning_tokens) +
      ' · 重试 ' + summary.retries + ' · 缺失/未知 ' + summary.missing_or_unknown_jobs + '/' + summary.attempts + ' 次；去重实例不明 ' + summary.dedupe_ambiguous_jobs + ' 次' +
      (summary.estimates.estimated_jobs ? ' · 另列~输入估算 ' + summary.estimates.input_only_subtotal + '（不计正式账单，无输出/思考估算）' : ' · 缺失部分未标定，不补0')
  }
  async function refreshUsage() {
    if (!state.displayed) return
    const serial = ++state.usageSerial, id = state.displayed.snapshot_id
    try {
      const result = await api('/api/reader/usage?' + new URLSearchParams({ id }))
      if (serial !== state.usageSerial || state.displayed?.snapshot_id !== id) return
      $('usage-historical').textContent = '所读版本之前已知：' + usageLine(result.historical)
      $('usage-current').textContent = '当前已知账单（含后续，非历史事实）：' + usageLine(result.current)
      if (result.persistence_failures) $('usage-current').textContent += ' · 计量写入失败 ' + result.persistence_failures + ' 次，已知小计可能缺项'
    } catch (e) { if (state.displayed?.snapshot_id === id) $('usage-historical').textContent = '账单暂不可用：' + e.message }
  }
  async function refreshPanels() {
    const serial = ++state.panelSerial, id = state.displayed.snapshot_id
    try {
      const args = new URLSearchParams({ id })
      const [dash, anchors, metrics] = await Promise.all([api('/api/reader/dashboard?' + args), api('/api/reader/anchors?' + args), api('/api/reader/metrics?' + args)])
      if (serial !== state.panelSerial || state.displayed?.snapshot_id !== id) return
      $('situation-direction').textContent = '当前主攻：' + (dash.current_direction || '意图未记录') + (dash.current_outcome ? ' · ' + dash.current_outcome : '')
      const plan = dash.next_native_plan
      $('situation-plan').textContent = '下一步原生计划：' + (plan ? plan.content || plan.text || '原生项未记录内容' : '未记录，不推测')
      const a = dash.acceptance
      $('situation-acceptance').textContent = (a.contract_origin === 'experiment_counterfactual' ? '实验反事实合同 · ' : '') + (a.criteria_status !== 'confirmed' ? '未设已确认验收标准' : a.total ? '验收实证：' + a.verified + '/' + a.total + ' 项' : '未设具体验收项')
      $('situation-quality').textContent = '主视图表达命中 ' + dash.readability_findings.length + ' 项（仅提示，不重写事实） · 原始前缀' + (dash.completeness.source_prefix_complete ? '完整' : '存在缺口/前史未知')
      $('fact-cards').replaceChildren()
      for (const item of dash.artifacts) $('fact-cards').append(element('p', '文件：' + item.path + ' · 观察到原生改动 · 未验/内容版本未知 · seq ' + item.seq, 'fact-card'))
      for (const issue of dash.unresolved_issues) $('fact-cards').append(element('p', '未解观察：' + (issue.http?.join('/') || issue.diagnostic || '诊断待查') + ' · ' + issue.occurrences + ' 次', 'fact-card'))
      for (const dead of dash.ruled_out_attempts) $('fact-cards').append(element('p', '有排除证据的旧尝试：' + dead.reason, 'fact-card'))
      if (!dash.artifacts.length && !dash.unresolved_issues.length && !dash.ruled_out_attempts.length) $('fact-cards').append(element('p', '该快照未记录这些事实；不表示整个任务已验收。'))
      $('anchor-list').replaceChildren()
      for (const anchor of anchors.items) {
        const button = element('button', anchor.title + ' · v' + anchor.tree_version + ' · seq ' + anchor.snapshot_seq)
        button.onclick = async () => {
          autoLock('阅读书签'); const serial = ++state.anchorSerial
          try {
            let meta = state.known.get(anchor.snapshot_id)
            if (!meta) meta = (await api('/api/reader/snapshot?' + new URLSearchParams({ id: anchor.snapshot_id }))).metadata
            if (serial !== state.anchorSerial) return
            state.known.set(meta.snapshot_id, meta); await load(meta, anchor.node_id, { explicit: true })
            if (serial !== state.anchorSerial || state.displayed.snapshot_id !== anchor.snapshot_id) return
            state.selectedAnchor = anchor; $('make-brief').disabled = !!trustedSource
            message('已选书签 ' + anchor.anchor_id + ' · 仅上下文坐标；后继在可见截止点另查。')
          } catch (e) { if (serial === state.anchorSerial) message('书签跳转未完成：' + e.message) }
        }
        $('anchor-list').append(button)
      }
      $('metrics-text').textContent = JSON.stringify(metrics, null, 2)
      refreshUsage()
    } catch (e) { if (serial === state.panelSerial) $('situation-quality').textContent = '本地事实视图暂不可用：' + e.message + '；不触发模型重试。' }
  }
  async function refreshBadges() {
    const serial = ++state.badgeSerial, displayed = state.displayed, latest = state.latest
    for (const old of [...$('world').querySelectorAll('.reader-change'), ...$('rail').querySelectorAll('.reader-change')]) old.remove()
    if (!state.locked || !displayed || !latest || displayed.scope_id !== latest.scope_id || displayed.ordinal >= latest.ordinal) return
    try {
      const result = await api('/api/reader/badges?' + new URLSearchParams({ id: latest.snapshot_id, from: displayed.snapshot_id, visible: state.projection.nodes.map(n => n.id).join(',') }))
      if (serial !== state.badgeSerial || state.displayed?.snapshot_id !== displayed.snapshot_id || !state.locked) return
      for (const badge of result.badges) {
        for (const card of [...$('world').querySelectorAll('[data-card-id]'), ...$('rail').querySelectorAll('[data-node-id]')]) {
          if ((card.dataset.cardId || card.dataset.nodeId) === badge.node_id) card.append(element('span', '有新进展 · ' + badge.changed_node_count + ' 节点', 'reader-change'))
        }
      }
    } catch (e) { if (serial === state.badgeSerial) message('更新徽章暂不可用；已锁定正文不受影响。') }
  }
  $('search-form').onsubmit = async event => {
    event.preventDefault(); autoLock('检索历史'); const id = state.displayed.snapshot_id
    try {
      const result = await api('/api/reader/search?' + new URLSearchParams({ id, q: $('search-query').value }))
      if (state.displayed.snapshot_id !== id) return
      $('search-results').replaceChildren()
      for (const item of result.items) {
        const b = element('button', item.title + ' · ' + item.node_id)
        b.onclick = () => { autoLock('定位历史节点'); load(state.displayed, item.node_id, { explicit: true }) }
        $('search-results').append(b)
      }
      if (!result.items.length) $('search-results').append(element('small', '当前所读快照没有字面匹配；未搜索未来版本。'))
    } catch (e) { message('检索未完成：' + e.message) }
  }
  $('pin-anchor').onclick = async () => {
    autoLock('保存书签')
    const id = state.displayed.snapshot_id, nodeId = state.selected
    try {
      const anchor = await api('/api/reader/anchors', { snapshot_id: id, node_id: nodeId })
      if (state.displayed.snapshot_id !== id) { message('旧版本书签已保存，未覆盖当前选择。'); return }
      state.selectedAnchor = anchor; $('make-brief').disabled = false; await refreshPanels(); message('已保存不可变上下文书签；不是磁盘还原点。')
    } catch (e) { message('书签保存未完成：' + e.message) }
  }
  $('make-brief').onclick = async () => {
    const anchor = state.selectedAnchor
    if (!anchor) return
    autoLock('阅读交接简报')
    try {
      const include = $('brief-postscript').checked, meta = include ? state.latest : state.displayed
      const result = await api('/api/reader/brief', { snapshot_id: meta.snapshot_id, anchor_id: anchor.anchor_id, guidance: $('brief-guidance').value, include_postscript: include })
      if (state.selectedAnchor?.anchor_id !== anchor.anchor_id) return
      state.brief = result; $('brief-text').textContent = result.preview + (result.postscript ? '\n\n## 事后附加排坑（不属于历史事实）\n' + JSON.stringify(result.postscript, null, 2) : '') + '\n\n预算：' + result.budget.status
      $('brief-text').textContent += '\n内容哈希（同内容可比较）：' + result.brief_digest + '\n锚点绑定哈希（启动须同时核对）：' + result.binding_digest + '\n恢复等级：' + result.restoration.restore_level + ' · 预览不会启动会话或创建工作区'
      $('brief-index').replaceChildren(); $('brief-index-records').textContent = ''
      for (const [handle, meta] of Object.entries(result.overflow_index || {})) {
        const button = element('button', handle.slice(0, 16) + '… · ' + meta.record_count + ' 条原记录')
        button.onclick = () => {
          if (state.brief?.binding_digest !== result.binding_digest) return
          $('brief-index-records').textContent = JSON.stringify(result.overflow_records[handle], null, 2)
        }
        $('brief-index').append(button)
      }
      $('download-brief').disabled = false; $('brief-panel').open = true
    } catch (e) { message('简报编译未完成：' + e.message) }
  }
  $('download-brief').onclick = () => {
    if (!state.brief) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(state.brief, null, 2)], { type: 'application/json' }))
    const a = element('a'); a.href = url; a.download = state.brief.anchor.anchor_id + '-context-only.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  for (const button of document.querySelectorAll('[data-action]')) button.onclick = async () => {
    try { await api('/api/action', { action: button.dataset.action }); message('已修改共享后台翻译状态；未改变你的阅读锁，也未暂停工作 Agent。'); await refresh() }
    catch (error) { message('翻译控制未完成：' + error.message) }
  }
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && state.projection?.breadcrumbs.length > 1) { e.preventDefault(); focusNode(state.projection.breadcrumbs.at(-2).node_id) }
  })
  CanvasPaneLayout.mount($('reader-workspace'), $('splitter'), responsive)
  new ResizeObserver(responsive).observe($('reader-workspace'))
  const step4 = scope.HumanloopStep4?.mount({ api, getState: () => state, focusNode, locateNode: locateStoryNode, evidence, onPreferencesChange: () => explainer?.invalidate() })
  const explainer = scope.HumanloopExplainer?.mount({ api, getState: () => state, getPreferences: () => step4.getPreferences(), trustedSource, focusNode, evidence })
  const study = scope.HumanloopStudy?.mount({ api, getState: () => state, getPreferences: () => step4.getPreferences(), trustedSource, focusNode, evidence })
  scope.HumanloopReader = { refresh, load, autoLock, focusNode, step4, explainer, study, getState: () => state }
  refresh(); setInterval(refresh, 1000)
})(globalThis)
