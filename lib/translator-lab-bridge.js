import http from 'node:http'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { randomBytes, randomUUID, createHash, timingSafeEqual } from 'node:crypto'
import { callNativeTranslator } from './translator-native-call.js'
import { routingBinding, routingView } from './translator-routing.js'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const PROMPT_REVISION = 'translator-v1.2.1'
function canonical(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}'
}
const hash = v => createHash('sha256').update(canonical(v)).digest('hex')
const fail = code => Object.assign(new Error(code), { code })
const fields = (v, allowed, required) => v && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).every(k => allowed.includes(k)) && required.every(k => k in v)

export async function createTranslatorLabBridge(ctx, { directory, resolveSelection, maxJobs = 1024 } = {}) {
  if (!path.isAbsolute(directory || '')) throw fail('ABSOLUTE_LAB_DIRECTORY_REQUIRED')
  if (!ctx?.llm?.prepareCall || typeof resolveSelection !== 'function') throw fail('NATIVE_HOST_SERVICES_REQUIRED')
  const registry = JSON.parse(await fs.readFile(path.join(root, 'translator/protocol-registry.json'), 'utf8'))
  const templates = new Map()
  for (const entry of Object.values(registry)) {
    for (const [name, sha] of Object.entries(entry.files)) {
      const raw = await fs.readFile(path.join(root, 'translator', name))
      if (createHash('sha256').update(raw).digest('hex') !== sha) throw fail('TEMPLATE_SOURCE_HASH_MISMATCH')
    }
    // Match Python read_text's universal newlines on Windows as well as Unix.
    let text = (await fs.readFile(path.join(root, 'translator', entry.prompt), 'utf8')).replace(/\r\n?/g, '\n') + '\ncontract=' + (await fs.readFile(path.join(root, 'translator', entry.contract), 'utf8')).trim()
    if (entry.examples) text += '\nfew_shots=' + (await fs.readFile(path.join(root, 'translator', entry.examples), 'utf8')).trim()
    if (hash(text) !== entry.sha256) throw fail('TEMPLATE_CONTENT_HASH_MISMATCH')
    templates.set(entry.revision, { ...entry, systemText: text })
  }
  const baselineManifest = JSON.parse(await fs.readFile(path.join(root, 'translator/baselines/v1.2.1/manifest.json'), 'utf8'))
  for (const [name, sha] of Object.entries(baselineManifest)) if (createHash('sha256').update(await fs.readFile(path.join(root, 'translator/baselines/v1.2.1', name))).digest('hex') !== sha) throw fail('BASELINE_SNAPSHOT_CHANGED')
  const promptSha = templates.get(PROMPT_REVISION).sha256
  const token = randomBytes(32).toString('base64url'), instanceId = randomUUID()
  const bindings = new Map(), jobs = new Map(), queue = []
  let active = null, disposed = false, authority
  const reply = (res, status, value) => { res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', 'Connection': 'close', 'X-Content-Type-Options': 'nosniff' }); res.end(JSON.stringify(value)) }
  const publicJob = j => ({ job_id: j.id, state: j.state, cancel_requested: j.controller.signal.aborted, upstream_cancel_confirmed: j.result?.receipt?.upstream_cancel_confirmed === true || j.receipt?.upstream_cancel_confirmed === true, ...(j.result ? { result: j.result } : {}), ...(j.code ? { error: j.code, receipt: j.receipt ?? null } : {}) })
  function pump() {
    if (active || disposed) return
    let job
    while ((job = queue.shift()) && job.state !== 'queued') {}
    if (!job) return
    active = job; job.state = 'running'
    const b = job.body
    const selectedTemplate = templates.get(b.prompt_revision)
    const userText = job.userText
    callNativeTranslator(ctx, { selection: b.pinned_selection, systemText: selectedTemplate.systemText, userText, reasoningMode: b.reasoning_mode, maxTokens: b.max_tokens, timeoutMs: b.timeout_ms, signal: job.controller.signal })
      .then(result => { Object.assign(result.receipt, { protocol: selectedTemplate.protocol, prompt_revision: selectedTemplate.revision, prompt_sha: selectedTemplate.sha256, ...(b.mapping_hash ? { mapping_hash: b.mapping_hash, compiler_revision: b.compiler_revision, replay_generation: b.replay_generation, source_epoch: b.source_epoch } : {}) }); job.result = result; job.state = job.controller.signal.aborted ? 'cancelled' : 'succeeded' })
      .catch(e => { job.state = job.controller.signal.aborted ? 'cancelled' : 'failed'; job.code = /^[A-Z_]+$/.test(e.code || '') ? e.code : 'NATIVE_CALL_FAILED'; job.receipt = e.receipt ? { ...e.receipt, protocol: selectedTemplate.protocol, prompt_revision: selectedTemplate.revision, prompt_sha: selectedTemplate.sha256 } : null })
      .finally(() => { active = null; pump() })
  }
  const server = http.createServer(async (req, res) => {
    try {
      // Refuse browser origins and authenticate before attaching a body reader.
      const auth = Buffer.from(req.headers.authorization || ''), want = Buffer.from('Bearer ' + token)
      if (req.headers.host !== authority || req.headers.origin || auth.length !== want.length || !timingSafeEqual(auth, want)) { reply(res, 403, { error: 'FORBIDDEN' }); return }
      const url = new URL(req.url, 'http://' + authority)
      if (req.method === 'GET' && url.pathname === '/v1/health') return reply(res, 200, { instance_id: instanceId, pid: process.pid, prompt_revision: PROMPT_REVISION, prompt_sha: promptSha, protocols: Object.fromEntries([...templates].map(([revision, e]) => [revision, { protocol: e.protocol, prompt_sha: e.sha256, ...(e.compiler_revision ? { compiler_revision: e.compiler_revision } : {}) }])) })
      if (req.method === 'GET' && url.pathname === '/v1/host-selection') {
        const sid = url.searchParams.get('host_session_id')
        if (!sid || sid.length > 256) throw fail('HOST_SESSION_ID_REQUIRED')
        const selection = await resolveSelection(sid)
        if (!selection || !['provider', 'model'].every(k => typeof selection[k] === 'string' && selection[k].length > 0)) throw fail('HOST_SELECTION_UNAVAILABLE')
        if (bindings.size >= 32) throw fail('BINDING_LIMIT')
        const pinned = { host_session_id: sid, provider: selection.provider, model: selection.model, ...(selection.reasoningEffort === undefined ? {} : { reasoningEffort: selection.reasoningEffort }), selection_source: selection.selection_source || 'session_projection', selection_binding_id: randomUUID() }
        bindings.set(pinned.selection_binding_id, pinned)
        return reply(res, 200, pinned)
      }
      const match = url.pathname.match(/^\/v1\/jobs\/([a-f0-9]{64})(\/cancel)?$/)
      if (match) {
        const job = jobs.get(match[1]); if (!job) return reply(res, 404, { error: 'UNKNOWN_JOB' })
        if (req.method === 'POST' && match[2]) { job.controller.abort(); if (job.state === 'queued') job.state = 'cancelled'; return reply(res, 200, publicJob(job)) }
        if (req.method === 'GET' && !match[2]) return reply(res, 200, publicJob(job))
      }
      if (req.method !== 'POST' || url.pathname !== '/v1/jobs') return reply(res, 404, { error: 'UNKNOWN_ENDPOINT' })
      if (req.headers['content-type'] !== 'application/json' || Number(req.headers['content-length'] || 0) > 65536) return reply(res, 413, { error: 'BODY_LIMIT_OR_TYPE' })
      const chunks = []; let size = 0
      for await (const chunk of req) { size += chunk.length; if (size > 65536) throw fail('BODY_LIMIT'); chunks.push(chunk) }
      let b
      try { b = JSON.parse(Buffer.concat(chunks).toString('utf8')) } catch { throw fail('INVALID_JSON') }
      const required = ['job_id', 'packet', 'prompt_revision', 'reasoning_mode', 'pinned_selection', 'max_tokens', 'timeout_ms']
      if (!fields(b, [...required, 'repair_context', 'protocol', 'prompt_sha', 'mapping_hash', 'compiler_revision', 'replay_generation', 'source_epoch'], required) || !/^[a-f0-9]{64}$/.test(b.job_id)) throw fail('INVALID_JOB_FIELDS')
      const selectedTemplate = templates.get(b.prompt_revision)
      if (!selectedTemplate || (b.protocol ?? 'imperative') !== selectedTemplate.protocol || b.protocol !== undefined && b.prompt_sha === undefined || b.prompt_sha !== undefined && b.prompt_sha !== selectedTemplate.sha256) throw fail('PROTOCOL_TEMPLATE_MISMATCH')
      if (selectedTemplate.protocol === 'imperative' && ['mapping_hash', 'compiler_revision', 'replay_generation', 'source_epoch'].some(k => k in b)) throw fail('INVALID_JOB_FIELDS')
      if (selectedTemplate.protocol === 'declarative' && b.compiler_revision !== selectedTemplate.compiler_revision) throw fail('COMPILER_REVISION_MISMATCH')
      if (selectedTemplate.protocol === 'declarative' && (!/^[a-f0-9]{64}$/.test(b.mapping_hash || '') || !Number.isSafeInteger(b.replay_generation) || b.replay_generation < 0 || !Number.isSafeInteger(b.source_epoch) || b.source_epoch < 0)) throw fail('ROUTING_BINDING_REQUIRED')
      if (!['follow_host', 'lowest_supported'].includes(b.reasoning_mode) || b.max_tokens !== 2048 || !Number.isSafeInteger(b.timeout_ms) || b.timeout_ms < 1 || b.timeout_ms > 60000) throw fail('INVALID_JOB_CONTROLS')
      const pinned = bindings.get(b.pinned_selection?.selection_binding_id)
      if (!pinned || canonical(pinned) !== canonical(b.pinned_selection)) throw fail('UNBOUND_SELECTION')
      if (b.repair_context !== undefined && (typeof b.repair_context !== 'string' || Buffer.byteLength(b.repair_context) > 2048)) throw fail('REPAIR_LIMIT')
      const p = b.packet
      if (p?.schema_version !== 'humanloop.translator-input/v3' || p?.privacy?.mode !== 'experiment_scoped_hmac' || Buffer.byteLength(canonical(p)) > 12288 || p?.limits?.max_output_tokens !== b.max_tokens || !p?.identity) throw fail('INVALID_FINAL_PACKET')
      const body = structuredClone(p); delete body.identity.request_hash
      if (hash(body) !== p.identity.request_hash) throw fail('PACKET_HASH_MISMATCH')
      let modelInput = p
      if (selectedTemplate.protocol === 'declarative') {
        const binding = routingBinding(p, hash)
        if (binding.mapping_hash !== b.mapping_hash) throw fail('ROUTING_MAPPING_MISMATCH')
        modelInput = routingView(p, binding)
        if (Buffer.byteLength(canonical(modelInput)) > 12288) throw fail('MODEL_VIEW_LIMIT')
      }
      const userText = canonical({ [selectedTemplate.protocol === 'declarative' ? 'input' : 'packet']: modelInput, ...(b.repair_context ? { repair_context: b.repair_context } : {}) })
      if (Buffer.byteLength(selectedTemplate.systemText) + Buffer.byteLength(userText) > 65536) throw fail('TOTAL_INPUT_LIMIT')
      const fingerprint = hash(b), old = jobs.get(b.job_id)
      if (old) return reply(res, old.fingerprint === fingerprint ? 200 : 409, old.fingerprint === fingerprint ? publicJob(old) : { error: 'JOB_ID_CONFLICT' })
      if (jobs.size >= maxJobs || queue.filter(j => j.state === 'queued').length >= 2) return reply(res, 429, { error: 'JOB_CAPACITY' })
      const job = { id: b.job_id, body: b, userText, fingerprint, state: 'queued', controller: new AbortController() }
      jobs.set(job.id, job); queue.push(job); pump(); reply(res, 202, publicJob(job))
    } catch (e) { if (!res.headersSent) reply(res, 400, { error: /^[A-Z_]+$/.test(e.code || '') ? e.code : 'INVALID_REQUEST' }) }
  })
  server.requestTimeout = 10000; server.headersTimeout = 10000
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
  authority = '127.0.0.1:' + server.address().port
  const descriptor = { instance_id: instanceId, pid: process.pid, started_at: new Date().toISOString(), url: 'http://' + authority, token, privacy: 'local_private_acl_not_attested' }
  const descriptorPath = path.join(directory, 'bridge.json'), temp = descriptorPath + '.' + instanceId + '.tmp'
  try {
    await fs.mkdir(directory, { recursive: true })
    try { await fs.writeFile(path.join(directory, '.gitignore'), '*\n!.gitignore\n', { flag: 'wx' }) } catch (e) { if (e.code !== 'EEXIST') throw e }
    await fs.writeFile(temp, JSON.stringify(descriptor), { mode: 0o600 }); await fs.rename(temp, descriptorPath)
  }
  catch (e) { server.close(); await fs.rm(temp, { force: true }); throw e }
  return { descriptor, async close() {
    disposed = true; for (const j of jobs.values()) j.controller.abort()
    await new Promise(resolve => server.close(resolve))
    try { const d = JSON.parse(await fs.readFile(descriptorPath, 'utf8')); if (d.instance_id === instanceId) await fs.unlink(descriptorPath) } catch {}
  } }
}

export function registerTranslatorLab(ctx, config = {}, log = () => {}) {
  if (config.translatorLabBridge !== true && process.env.HLB_TRANSLATOR_LAB !== '1') return false
  const directory = config.translatorLabDir || process.env.HLB_TRANSLATOR_LAB_DIR || path.join(root, 'work/translator-lab')
  if (!path.isAbsolute(directory)) throw fail('ABSOLUTE_LAB_DIRECTORY_REQUIRED')
  if (typeof ctx?.inject !== 'function') { log('warn', 'translator lab unavailable: optional injection missing'); return false }
  ctx.inject(['llm', 'agents', 'sessionProjections'], scope => {
    let bridge, disposed = false
    scope.effect?.(() => () => { disposed = true; bridge?.close().catch(() => {}) })
    createTranslatorLabBridge(scope, { directory, resolveSelection: sid => {
      return readHostSelection(scope, sid)
    } }).then(b => { bridge = b; if (disposed) b.close().catch(() => {}); else log('info', 'translator lab ready (loopback; descriptor private)') }).catch(e => log('warn', 'translator lab startup failed (' + startupErrorCode(e) + '); main plugin unchanged'))
  })
  return true
}

export function readHostSelection(scope, sid) {
  const agent = scope.agents.get(sid), session = agent?.session
  if (!session) return null
  try {
    const s = scope.sessionProjections.stateOf(session, 'modelSelection')
    const selected = s?.pending ?? s?.lastUsed
    if (selected) return { ...selected, selection_source: 'session_projection' }
  } catch {}
  try {
    const selected = agent.model?.current?.()
    return selected ? { ...selected, selection_source: 'agent_model_current' } : null
  } catch { return null }
}

export function startupErrorCode(error) {
  // Exception messages may embed descriptor paths or credentials; preserve codes,
  // not arbitrary host exception bodies.
  return typeof error?.code === 'string' && /^[A-Z0-9_]{1,80}$/.test(error.code) ? error.code : 'STARTUP_ERROR'
}
