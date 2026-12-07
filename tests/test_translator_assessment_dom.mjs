import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
const scope = {}
vm.runInNewContext(fs.readFileSync(new URL('../translator/view.js', import.meta.url), 'utf8'), scope)
const view = scope.HumanloopView
let checks = 0
const unassessed = { verdict: null, assessment: { criteria: 'confirmed', state: 'not_assessed', basis: null }, suggested_action: 'continue', findings: [] }
assert.equal(view.assessmentLabel(unassessed), '有验收标准 · 本批未评估'); checks++
assert.equal(view.assessmentLabel({ verdict: 'no_criteria', assessment: { criteria: 'absent' } }), '未设已确认验收标准'); checks++
assert.equal(view.assessmentLabel({ verdict: 'no_criteria', assessment: { criteria: 'unconfirmed' } }), '验收标准尚未确认'); checks++
assert.equal(view.eligible({ alignment: unassessed, ask: null }, 'quiet_guard'), false); checks++
assert.equal(view.eligible({ alignment: unassessed, ask: null }, 'proactive_patrol'), false); checks++
assert.equal(view.eligible({ alignment: { ...unassessed, verdict: 'blocked', assessment: { criteria: 'confirmed', state: 'assessed', basis: 'deterministic_signal' } } }, 'quiet_guard'), true); checks++
console.log(JSON.stringify({ ok: true, checks, source: 'view_unit_fixture', real_native_calls: 0 }))
