import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import http from 'node:http'
import { createHash } from 'node:crypto'
import { createTranslatorLabBridge, registerTranslatorLab, PROMPT_REVISION, readHostSelection, startupErrorCode } from '../lib/translator-lab-bridge.js'

let checks = 0, prepares = 0, streams = 0
const canonical = v => v === null || typeof v !== 'object' ? JSON.stringify(v) : Array.isArray(v) ? '[' + v.map(canonical).join(',') + ']' : '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canonical(v[k])).join(',') + '}'
const hash = v => createHash('sha256').update(canonical(v)).digest('hex')
const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'hlb-lab-test-'))
const ctx = { llm: { async prepareCall(config, signal, configure) {
  prepares++
  const { provider, model, ...controls } = config
  const resolved = { provider, model, ...configure(controls, {}) }
  return { config: resolved, stream(args) {
    streams++; assert.deepEqual(args.tools, []); assert.equal(args.messages.length, 2)
    return (async function * () { yield { type: 'text-delta', text: '{}' }; yield { type: 'finish', reason: { kind: 'stop' } } })()
  } }
} } }
const bridge = await createTranslatorLabBridge(ctx, { directory, resolveSelection: sid => sid === 'fixture-session' ? { provider: 'fixture', model: 'fixture-model' } : null })
const { url, token } = bridge.descriptor
async function request(method, endpoint, data, extra = {}) {
  return new Promise((resolve, reject) => {
    const raw = data === undefined ? null : JSON.stringify(data)
    const req = http.request(url + endpoint, { method, headers: { Authorization: 'Bearer ' + token, ...(raw ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(raw) } : {}), ...extra } }, res => {
      let body = ''; res.on('data', c => { body += c }); res.on('end', () => resolve({ status: res.statusCode, body: JSON.parse(body) }))
    }); req.on('error', reject); req.end(raw)
  })
}
try {
  assert.equal(registerTranslatorLab({ inject() { throw Error('must not inject') } }, {}), false); checks++
  assert.equal((await request('GET', '/v1/health')).body.instance_id, bridge.descriptor.instance_id); checks++
  const expectedSystem = await fs.readFile(new URL('../translator/system-prompt.txt', import.meta.url), 'utf8') + '\ncontract=' + (await fs.readFile(new URL('../translator/output-contract.json', import.meta.url), 'utf8')).trim()
  assert.equal((await request('GET', '/v1/health')).body.prompt_sha, hash(expectedSystem)); checks++
  assert.equal((await request('GET', '/v1/health', undefined, { Authorization: 'wrong' })).status, 403); checks++
  assert.equal((await request('GET', '/v1/health', undefined, { Origin: 'https://example.test' })).status, 403); checks++
  assert.equal((await request('GET', '/v1/health', undefined, { Host: 'localhost:1' })).status, 403); checks++
  assert.equal((await request('GET', '/v1/host-selection?host_session_id=missing')).body.error, 'HOST_SELECTION_UNAVAILABLE'); checks++
  const pinned = (await request('GET', '/v1/host-selection?host_session_id=fixture-session')).body
  assert.equal(pinned.host_session_id, 'fixture-session'); checks++
  const packet = { schema_version: 'humanloop.translator-input/v3', identity: { session_id: 'replay-not-host' }, privacy: { mode: 'experiment_scoped_hmac' }, limits: { max_output_tokens: 2048 } }
  packet.identity.request_hash = hash(packet)
  const job = { job_id: 'a'.repeat(64), packet, prompt_revision: PROMPT_REVISION, reasoning_mode: 'lowest_supported', pinned_selection: pinned, max_tokens: 2048, timeout_ms: 2000 }
  assert.equal((await request('POST', '/v1/jobs', { ...job, messages: [] })).status, 400); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, pinned_selection: { ...pinned, model: 'arbitrary' } })).body.error, 'UNBOUND_SELECTION'); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, packet: { ...packet, altered: true } })).body.error, 'PACKET_HASH_MISMATCH'); checks++
  assert.equal((await request('POST', '/v1/jobs', job)).status, 202)
  const result = await request('GET', '/v1/jobs/' + job.job_id)
  assert.equal(result.body.state, 'succeeded'); assert.equal(result.body.result.receipt.resolved_config.model, 'fixture-model'); checks++
  assert.equal((await request('POST', '/v1/jobs', job)).status, 200); assert.equal(prepares, 1); assert.equal(streams, 1); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, timeout_ms: 1000 })).status, 409); checks++
  assert.equal((await request('POST', '/v1/jobs', { ...job, repair_context: 'x'.repeat(65536) })).status, 413); checks++
  assert.equal((await request('GET', '/v1/jobs/' + 'b'.repeat(64))).status, 404); checks++
  assert.equal((await request('POST', '/v1/jobs/' + job.job_id + '/cancel')).body.cancel_requested, true); checks++
} finally { await bridge.close() }
await assert.rejects(fs.readFile(path.join(directory, 'bridge.json'))); checks++
{
  let calls = 0
  const agent = { session: {}, model: { current() { calls++; return { provider: 'p', model: 'm', reasoningEffort: 'low' } } } }
  const scope = { agents: { get() { return agent } }, sessionProjections: { stateOf() { return { pending: null, lastUsed: null } } } }
  assert.equal(readHostSelection(scope, 'empty').selection_source, 'agent_model_current'); assert.equal(calls, 1); checks++
  scope.sessionProjections.stateOf = () => ({ pending: { provider: 'p', model: 'pending', reasoningEffort: 'high' }, lastUsed: { provider: 'p', model: 'old' } })
  assert.equal(readHostSelection(scope, 's').model, 'pending'); assert.equal(calls, 1); checks++
  scope.sessionProjections.stateOf = () => { throw Error('deprecated') }
  assert.equal(readHostSelection(scope, 's').selection_source, 'agent_model_current'); checks++
  agent.model.current = () => undefined
  assert.equal(readHostSelection(scope, 's'), null); checks++
  assert.equal(startupErrorCode({ code: 'EACCES', message: 'PRIVATE_SENTINEL' }), 'EACCES')
  assert.equal(startupErrorCode({ message: 'PRIVATE_SENTINEL' }), 'STARTUP_ERROR'); checks++
}
{
  const notDirectory = path.join(directory, 'not-directory')
  await fs.writeFile(notDirectory, 'fixture')
  const logs = [], scope = { ...ctx, agents: { get() {} }, sessionProjections: { stateOf() {} }, effect() {} }
  registerTranslatorLab({ inject(services, cb) { cb(scope) } }, { translatorLabBridge: true, translatorLabDir: notDirectory }, (level, message) => logs.push(message))
  for (let i = 0; i < 100 && !logs.length; i++) await new Promise(resolve => setTimeout(resolve, 10))
  assert.ok(logs.some(m => /startup failed \((EEXIST|ENOTDIR)\)/.test(m))); checks++
}
console.log(JSON.stringify({ ok: true, checks, source: 'unit_fixture', real_native_calls: 0 }))
