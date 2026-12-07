;(function (scope) {
  'use strict'
  const node = id => document.getElementById(id)
  const rows = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(node('data').textContent), c => c.charCodeAt(0))))
  const arm = node('arm'), sensitivity = node('sensitivity'), slider = node('cut'), positions = new Map()
  const arms = ['A1', 'A2', 'B1', 'B2']
  if (rows.some(r => r.arm === 'observer')) arms.push('observer')
  for (const id of arms) { const option = document.createElement('option'); option.value = id; option.textContent = id; arm.append(option) }
  arm.value = rows[0]?.arm || 'A1'
  let k = 0, timer = null
  const view = new HumanloopView.IntentView(node('tree'))
  const filtered = () => rows.filter(r => r.arm === arm.value)
  function render() {
    const selected = filtered(); k = Math.max(0, Math.min(k, selected.length - 1)); const r = selected[k]
    slider.max = Math.max(0, selected.length - 1); slider.value = k; positions.set(arm.value, k)
    const assessment = HumanloopView.assessmentLabel(r?.alignment)
    node('position').textContent = r ? arm.value + ' · 快照 ' + (k + 1) + '/' + selected.length + ' · 本次尝试 cut ' + r.cut + ' · 最后已提交 seq ' + (r.tree?.through_seq ?? '无') + ' · ' + r.status + (assessment ? ' · ' + assessment : '') : arm.value + ' 尚无真实语义结果'
    const changed = view.render(r?.tree, r?.batch_diff || [], r?.boundary_markers || [], JSON.stringify([arm.value, k, r?.cut, r?.tree?.version]), arm.value)
    if (changed) HumanloopView.transitions(node('transitions'), r?.tree)
    node('caption').textContent = r?.now_caption || '等待已提交意图'
    node('empty').hidden = !!r?.tree?.nodes?.length
    node('alignment').textContent = r && HumanloopView.eligible(r, sensitivity.value) ? JSON.stringify({ alignment: r.alignment, ask: r.ask }, null, 2) : '当前无须打扰；完整判定仍保留在本地记录中'
    node('facts').textContent = r ? JSON.stringify(r.facts, null, 2) : ''
  }
  function pause() { clearInterval(timer); timer = null }
  arm.onchange = () => { pause(); k = positions.get(arm.value) || 0; render() }
  sensitivity.onchange = render
  node('pause').onclick = pause
  node('next').onclick = () => { pause(); k = Math.min(k + 1, filtered().length - 1); render() }
  node('back').onclick = () => { pause(); k = Math.max(k - 1, 0); render() }
  node('play').onclick = () => { pause(); timer = setInterval(() => { if (k >= filtered().length - 1) return pause(); k++; render() }, 1000) }
  slider.oninput = () => { pause(); k = Number(slider.value); render() }
  scope.HumanloopReview = { render, view, filtered }
  render()
})(globalThis)
