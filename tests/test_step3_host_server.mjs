import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { createHostRuntime } from '../lib/host-runtime.js'

const [port, workspace, task] = process.argv.slice(2)
if (!port || !workspace || !task) throw Error('usage: node test_step3_host_server.mjs PORT TEMP_WORKSPACE TEMP_TASK')
const base = `http://127.0.0.1:${port}`
const hooks = {}, effects = [], messages = []
const agent = { status: 'idle', session: { id: 'host-control-test', cwd: workspace },
  ctx: { systemPrompt: { section() { return () => {} }, context() { return () => {} } } },
  async followup(message) { messages.push(message) } }
const runtime = createHostRuntime({ on(k, f) { hooks[k] = f }, effect(f) { effects.push(f) } },
  { host: '127.0.0.1', port: Number(port), token: () => null })
let checks = 0
const ok = (condition, message) => { assert.ok(condition, message); checks++ }
async function request(path, body) {
  const response = await fetch(base + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  return { status: response.status, value: await response.json() }
}
const state = async () => (await request(`/api/tasks/${task}/control`)).value
let serial = 0
async function control(action, extra = {}) {
  const s = await state()
  return request(`/api/tasks/${task}/control`, { action, run_id: s.run_id, epoch: s.epoch,
    binding_revision: s.binding_revision, request_id: 'integration-' + ++serial, ...extra })
}
try {
  await hooks['agent/created']({ agent })
  ok((await state()).gate === 'running', 'initial gate')
  for (const [key, bad] of [['run_id', 'old-run'], ['epoch', -1], ['binding_revision', -1], ['request_id', '']]) {
    const response = await control('pause', { [key]: bad })
    ok(response.status === 400, 'fence ' + key)
  }
  ok((await control('pause', { recorded_only: true })).status === 400, 'history cannot control live')
  const pause = await control('pause')
  ok(pause.status === 200, 'pause accepted')
  const blocked = await runtime.pre({ agent, name: 'read', arguments: { path: 'a.txt' }, callId: 'integration-denied' })
  ok(blocked.allow === false, 'real host runtime sees blocked gate')
  await fs.writeFile(workspace + '/a.txt', 'drift written only in test temporary workspace')
  const drift = await control('continue')
  ok(drift.status === 400 && drift.value.error.includes('workspace_drift'), 'drift rejected')
  const review = await control('workspace_review')
  ok(review.status === 200, 'review captured')
  const text = 'Read the temporary test file and report; no model will execute this.'
  const preview = await control('preflight', { text })
  const s = await state()
  const body = { action: 'guide', run_id: s.run_id, epoch: s.epoch, binding_revision: s.binding_revision,
    request_id: 'integration-guide-once', text, preview_hash: preview.value.preview_hash,
    review_workspace_digest: review.value.workspace_review.digest }
  const guide = await request(`/api/tasks/${task}/control`, body)
  ok(guide.status === 200, 'reviewed guidance accepted')
  const replay = await request(`/api/tasks/${task}/control`, body)
  ok(replay.value.delivery.delivery_id === guide.value.delivery.delivery_id, 'duplicate request reuses delivery')
  await hooks['agent/pre-step']({ agent }, async () => {})
  await hooks['agent/pre-step']({ agent }, async () => {})
  ok(messages.length === 1 && messages[0].id === guide.value.delivery.delivery_id, 'followup once with exact delivery id')
  const after = await state()
  ok(after.latest_delivery.status === 'delivered', 'delivered receipt, not inferred reply')
  ok(after.replied === 'requires_correlated_native_events', 'mock followup does not prove native reply')
  const exec = { agent, name: 'read', arguments: { path: 'a.txt' }, callId: 'integration-read' }
  ok((await runtime.pre(exec)).allow === true, 'new admission after reviewed continue')
  await runtime.post(exec, { content: [{ type: 'text', text: 'test result, no actual tool' }] })
  const exported = (await request(`/api/tasks/${task}/export`)).value
  ok(exported.calls.some(c => c.dsh_call_id === 'integration-read' && c.done), 'same native call completed')
  console.log(JSON.stringify({ checks, host: 'mock', server: 'real_local_temporary', model_calls: 0,
    real_tools_executed: 0, native_acceptance: 'not_performed' }))
} finally {
  for (const f of effects) { const dispose = f(); if (typeof dispose === 'function') dispose() }
}
