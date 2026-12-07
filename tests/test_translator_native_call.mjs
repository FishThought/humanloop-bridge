import assert from 'node:assert/strict'
import { callNativeTranslator } from '../lib/translator-native-call.js'

let checks = 0
const options = { selection: { provider: 'fixture', model: 'fixture-model', reasoningEffort: 'high' }, systemText: 'fixture instruction', userText: 'fixture packet' }
function fixture(chunks, info = { reasoning: { efforts: [{ id: 'high' }, { id: 'low' }, { id: 'none' }] } }) {
  const state = { prepares: 0, streams: 0 }
  const ctx = { llm: { async prepareCall(config, signal, configure) {
    state.prepares++
    const { provider, model, ...controls } = config
    const configured = configure(Object.freeze(controls), info)
    const prepared = Object.freeze({ provider, model, ...configured, maxTokens: configured.maxTokens ?? 333 })
    return { config: prepared, adapterDefaults: { maxTokens: true }, stream(args) {
      state.streams++; state.args = args
      for (const [k, v] of Object.entries(prepared)) assert.equal(args[k], v)
      return (async function * () { for (const chunk of chunks) yield chunk })()
    } }
  } } }
  return { ctx, state }
}
const stop = { type: 'finish', reason: { kind: 'stop' } }
async function reject(chunks, code, extra = {}) {
  const { ctx } = fixture(chunks)
  await assert.rejects(callNativeTranslator(ctx, { ...options, ...extra }), e => e.code === code)
  checks++
}
{
  const { ctx, state } = fixture([{ type: 'reasoning-delta', text: 'fixture thought' }, { type: 'text-delta', text: '{}' }, { type: 'usage', usage: { fixtureTokens: 7 } }, stop])
  const r = await callNativeTranslator(ctx, options)
  assert.equal(state.prepares, 1); assert.equal(state.streams, 1)
  assert.equal(r.receipt.resolved_config.reasoningEffort, 'none')
  assert.deepEqual(r.receipt.available_efforts, ['high', 'low', 'none'])
  assert.equal(r.receipt.resolved_config.maxTokens, 2048)
  assert.equal(state.args.messages.length, 2); assert.deepEqual(state.args.tools, [])
  assert.equal(r.receipt.usage_chunks[0].fixtureTokens, 7)
  assert.ok(r.receipt.ttft_text_ms >= 0); assert.ok(r.receipt.first_reasoning_ms >= 0)
  checks++
}
{
  const { ctx } = fixture([{ type: 'text-delta', text: '{}' }, stop])
  const r = await callNativeTranslator(ctx, { ...options, reasoningMode: 'follow_host' })
  assert.deepEqual(r.receipt.available_efforts, ['high', 'low', 'none']); assert.equal(r.receipt.resolved_config.reasoningEffort, 'high'); assert.equal(r.receipt.usage_status, 'unreported');checks++
}
{
  const { ctx } = fixture([{ type: 'text-delta', text: '{}' }, stop], {})
  const r = await callNativeTranslator(ctx, options)
  assert.equal(r.receipt.available_efforts, null); assert.equal(r.receipt.available_efforts_status, 'unreported'); assert.equal(r.receipt.resolved_config.reasoningEffort, undefined);checks++
}
{
  const { ctx, state } = fixture([], { reasoning: { efforts: [{ id: 'custom-mode' }] } })
  await assert.rejects(callNativeTranslator(ctx, options), e => e.code === 'LOWEST_EFFORT_UNRANKED')
  assert.equal(state.streams, 0);checks++
}
await reject([{ type: 'text-delta', text: '{}' }], 'MISSING_FINISH')
await reject([{ type: 'finish', reason: { kind: 'error' } }], 'NATIVE_FINISH_ERROR')
await reject([{ type: 'finish', reason: { kind: 'length' } }], 'NATIVE_FINISH_LENGTH')
await reject([stop], 'EMPTY_TRANSLATION')
await reject([{ type: 'text-delta', text: '汉'.repeat(20) }, stop], 'TEXT_BYTE_LIMIT', { maxTextBytes: 30 })
await reject([{ type: 'reasoning-delta', text: 'x'.repeat(60) }, stop], 'REASONING_BYTE_LIMIT', { maxReasoningBytes: 30 })
await reject([{ type: 'tool-call', name: 'DO_NOT_EXECUTE' }, stop], 'UNEXPECTED_TOOL_OUTPUT')
await reject([{ type: 'text-delta', text: '{}' }, stop, { type: 'text-delta', text: 'late' }], 'DATA_AFTER_FINISH')
await reject([{ type: 'usage', usage: { huge: 'x'.repeat(100) } }], 'USAGE_BYTE_LIMIT', { maxUsageBytes: 30 })
{
  const { ctx, state } = fixture([])
  await assert.rejects(callNativeTranslator(ctx, { ...options, maxInputBytes: 1 }), e => e.code === 'INPUT_BYTE_LIMIT')
  assert.equal(state.prepares, 0); checks++
}
{
  const ctx = { llm: { prepareCall: () => new Promise(() => {}) } }
  await assert.rejects(callNativeTranslator(ctx, { ...options, timeoutMs: 10 }), e => e.code === 'LLM_TIMEOUT' && e.receipt.upstream_cancel_confirmed === false)
  checks++
}
{
  const { ctx, state } = fixture([{ type: 'text-delta', text: '{}' }, stop])
  const controller = new AbortController(); controller.abort()
  await assert.rejects(callNativeTranslator(ctx, { ...options, signal: controller.signal }), e => e.code === 'CALLER_ABORTED')
  assert.equal(state.prepares, 0)
  checks++
}
console.log(JSON.stringify({ ok: true, checks, source: 'unit_fixture', real_native_calls: 0 }))
