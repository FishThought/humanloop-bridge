import assert from 'node:assert/strict'
import http from 'node:http'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { createTranslatorLabBridge } from '../lib/translator-lab-bridge.js'
import { routingBinding } from '../lib/translator-routing.js'

const canonical = v => v === null || typeof v !== 'object' ? JSON.stringify(v) : Array.isArray(v) ? '[' + v.map(canonical).join(',') + ']' : '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canonical(v[k])).join(',') + '}'
const hash = v => createHash('sha256').update(canonical(v)).digest('hex')
const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'hlb-protocols-'))
const calls = []
const ctx = { llm: { async prepareCall(config, signal, configure) {
  return { config: { ...config, ...configure({}, {}) }, stream(args) {
    calls.push(args)
    return (async function * () { yield { type: 'text-delta', text: '{}' }; yield { type: 'finish', reason: { kind: 'stop' } } })()
  } }
} } }
const bridge = await createTranslatorLabBridge(ctx, { directory, resolveSelection: () => ({ provider: 'fixture', model: 'fixture' }) })
let checks = 0
async function request(method, endpoint, data) {
  return new Promise((resolve, reject) => {
    const raw = data === undefined ? null : JSON.stringify(data)
    const req = http.request(bridge.descriptor.url + endpoint, { method, headers: { Authorization: 'Bearer ' + bridge.descriptor.token, ...(raw ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(raw) } : {}) } }, res => {
      let body = ''; res.on('data', c => { body += c }); res.on('end', () => resolve({ status: res.statusCode, body: JSON.parse(body) }))
    }); req.on('error', reject); req.end(raw)
  })
}
try {
  const health = (await request('GET', '/v1/health')).body
  assert.equal(Object.keys(health.protocols).length, 3); checks++
  const pinned = (await request('GET', '/v1/host-selection?host_session_id=fixture')).body
  const packet = { schema_version: 'humanloop.translator-input/v3', identity: { session_id: 'replay-fixture', epoch: 0 }, privacy: { mode: 'experiment_scoped_hmac' }, limits: { max_output_tokens: 2048 },
    delta_blocks: [{ id: 'long-real-group-id', delta_key: { group_id: 'long-real-group-id', revision: 1, after_seq: 0, through_seq: 2 }, actions: [], changes: [], todo_delta: [], decision_cues: [{ basis: 'model_text', source_refs: ['E1:0'], spans: [{ text: '核对入口' }] }], result_excerpts: [{ text: 'HTTP 403', source_refs: ['E2:0'] }] }],
    tree: { nodes: [], active_path: [], editable_node_ids: [] }, task: {}, memory: {}, scope: {}, carry: { pending_calls: [] } }
  packet.identity.request_hash = hash(packet)
  const map = routingBinding(packet, hash)
  const job = { job_id: '1'.repeat(64), packet, protocol: 'declarative', prompt_revision: 'translator-v1.3.2', prompt_sha: health.protocols['translator-v1.3.2'].prompt_sha,
    mapping_hash: map.mapping_hash, compiler_revision: health.protocols['translator-v1.3.2'].compiler_revision, replay_generation: 3, source_epoch: 0, pinned_selection: pinned, reasoning_mode: 'lowest_supported', max_tokens: 2048, timeout_ms: 2000 }
  assert.equal(job.compiler_revision, 'compiler-v1.3.2'); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, compiler_revision: 'compiler-v1.3' })).body.error, 'COMPILER_REVISION_MISMATCH'); checks++
  for (const mutation of [{ protocol: 'imperative' }, { prompt_revision: 'arbitrary' }, { prompt_sha: 'a'.repeat(64) }]) {
    assert.equal((await request('POST', '/v1/jobs', { ...job, ...mutation })).body.error, 'PROTOCOL_TEMPLATE_MISMATCH'); checks++
  }
  assert.equal((await request('POST', '/v1/jobs', { ...job, mapping_hash: '0'.repeat(64) })).body.error, 'ROUTING_MAPPING_MISMATCH'); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, replay_generation: -1 })).body.error, 'ROUTING_BINDING_REQUIRED'); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, messages: [] })).status, 400); checks++
  assert.equal((await request('POST', '/v1/jobs', job)).status, 202)
  const result = (await request('GET', '/v1/jobs/' + job.job_id)).body
  assert.equal(result.state, 'succeeded'); assert.equal(result.result.receipt.protocol, 'declarative'); checks++
  assert.equal(result.result.receipt.mapping_hash, map.mapping_hash); assert.equal(result.result.receipt.replay_generation, 3); checks++
  const input = JSON.parse(calls[0].messages[1].content[0].text)
  assert.equal(input.input.groups[0].id, 'G1'); assert.deepEqual(input.input.groups[0].supports, ['G1.tool', 'G1.report']); checks++
  assert.ok(!JSON.stringify(input).includes('long-real-group-id')); assert.ok(!JSON.stringify(input).includes(packet.identity.request_hash)); checks++
  const other = { ...job, job_id: '2'.repeat(64), prompt_revision: 'translator-v1.3.2-fewshot6', prompt_sha: health.protocols['translator-v1.3.2-fewshot6'].prompt_sha }
  assert.equal((await request('POST', '/v1/jobs', other)).status, 202)
  assert.equal((await request('GET', '/v1/jobs/' + other.job_id)).body.state, 'succeeded'); checks++
  assert.notEqual(calls[0].messages[0].content[0].text, calls[1].messages[0].content[0].text); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...other, job_id: job.job_id })).status, 409); checks++
  assert.equal(calls.length, 2); checks++
} finally { await bridge.close() }
console.log(JSON.stringify({ ok: true, checks, source: 'unit_fixture', real_native_calls: 0 }))
