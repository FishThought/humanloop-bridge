// A standalone prepared call, not an Agent turn or an HTTP proxy.
import { performance } from 'node:perf_hooks'

const effortOrder = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
const publicConfig = config => Object.fromEntries(['provider', 'model', 'reasoningEffort', 'maxTokens'].filter(k => config[k] !== undefined).map(k => [k, config[k]]))
function fault(code) { const error = new Error(code); error.code = code; return error }
function abortable(promise, signal) {
  if (signal.aborted) return Promise.reject(signal.reason || fault('ABORTED'))
  return new Promise((resolve, reject) => {
    const cancel = () => reject(signal.reason || fault('ABORTED'))
    signal.addEventListener('abort', cancel, { once: true })
    Promise.resolve(promise).then(resolve, reject).finally(() => signal.removeEventListener('abort', cancel))
  })
}

export async function callNativeTranslator(ctx, {
  selection, systemText, userText, reasoningMode = 'lowest_supported', maxTokens = 2048,
  timeoutMs = 25000, maxTextBytes = 32768, maxReasoningBytes = 65536,
  maxUsageBytes = 16384, maxInputBytes = 65536, signal,
}) {
  if (!ctx?.llm?.prepareCall) throw fault('HOST_PREPARE_CALL_UNAVAILABLE')
  if (!selection || !['provider', 'model'].every(k => typeof selection[k] === 'string' && selection[k].trim())) throw fault('PINNED_ROUTE_REQUIRED')
  if (!['follow_host', 'lowest_supported'].includes(reasoningMode)) throw fault('INVALID_REASONING_MODE')
  if (![maxTokens, timeoutMs, maxTextBytes, maxReasoningBytes, maxUsageBytes, maxInputBytes].every(x => Number.isSafeInteger(x) && x > 0) || timeoutMs > 60000) throw fault('INVALID_CALL_LIMITS')
  if (typeof systemText !== 'string' || typeof userText !== 'string' || !systemText.trim() || !userText.trim()) throw fault('TWO_TEXT_MESSAGES_REQUIRED')
  if (Buffer.byteLength(systemText, 'utf8') + Buffer.byteLength(userText, 'utf8') > maxInputBytes) throw fault('INPUT_BYTE_LIMIT')
  const start = performance.now(), controller = new AbortController()
  const forwardAbort = () => controller.abort(fault('CALLER_ABORTED'))
  signal?.addEventListener('abort', forwardAbort, { once: true })
  if (signal?.aborted) forwardAbort()
  const timer = setTimeout(() => controller.abort(fault('LLM_TIMEOUT')), timeoutMs)
  let iterator, complete = false, text = '', reasoningBytes = 0, usageBytes = 0
  const receipt = {
    transport: 'ctx.llm.prepareCall().stream', requested_reasoning_mode: reasoningMode,
    requested_config: null, resolved_config: null, adapter_defaults: null, available_efforts: null, available_efforts_status: 'not_observed',
    preparation_ms: null, dispatch_ms: null, first_reasoning_ms: null, ttft_text_ms: null,
    total_ms: null, reasoning_characters: 0, text_bytes: 0, usage_chunks: [],
    usage_status: 'unreported', finish_kind: null, cancel_requested: false, upstream_cancel_confirmed: false,
  }
  try {
    if (controller.signal.aborted) throw controller.signal.reason
    const route = { provider: selection.provider, model: selection.model, maxTokens }
    if (selection.reasoningEffort !== undefined) route.reasoningEffort = selection.reasoningEffort
    receipt.requested_config = publicConfig(route)
    const prepared = await abortable(ctx.llm.prepareCall(route, controller.signal, (controls, modelInfo) => {
      const observed = modelInfo?.reasoning?.efforts
      if (Array.isArray(observed) && observed.length <= 32 && observed.every(e => typeof e?.id === 'string' && /^[a-zA-Z0-9_-]{1,32}$/.test(e.id))) {
        receipt.available_efforts = [...new Set(observed.map(e => e.id))]
        receipt.available_efforts_status = 'reported_by_host_metadata'
      } else receipt.available_efforts_status = observed === undefined ? 'unreported' : 'invalid_metadata_not_exported'
      if (reasoningMode === 'follow_host') return { ...controls }
      const result = { ...controls }
      const efforts = modelInfo?.reasoning?.efforts
      if (efforts === undefined) { delete result.reasoningEffort; return result }
      if (!Array.isArray(efforts) || !efforts.length || efforts.some(e => typeof e?.id !== 'string')) throw fault('INVALID_REASONING_METADATA')
      const ids = efforts.map(e => e.id)
      const selected = effortOrder.find(e => ids.includes(e))
      if (!selected) throw fault('LOWEST_EFFORT_UNRANKED')
      result.reasoningEffort = selected
      return result
    }), controller.signal)
    if (!prepared?.config || typeof prepared.stream !== 'function') throw fault('INVALID_PREPARED_HANDLE')
    receipt.preparation_ms = performance.now() - start
    receipt.resolved_config = publicConfig(prepared.config)
    receipt.adapter_defaults = prepared.adapterDefaults ? Object.fromEntries(['reasoningEffort', 'maxTokens'].filter(k => typeof prepared.adapterDefaults[k] === 'boolean').map(k => [k, prepared.adapterDefaults[k]])) : null
    const dispatch = performance.now()
    receipt.dispatch_ms = dispatch - start
    const messages = [
      { role: 'system', content: [{ type: 'text', text: systemText }], source: { kind: 'system-prompt' } },
      { role: 'user', content: [{ type: 'text', text: userText }], source: { kind: 'user' } },
    ]
    // Every resolved control must be preserved: prepared handles reject drift.
    iterator = prepared.stream({ ...prepared.config, messages, tools: [], signal: controller.signal })[Symbol.asyncIterator]()
    for (;;) {
      const item = await abortable(iterator.next(), controller.signal)
      if (item.done) break
      const chunk = item.value
      if (!chunk || typeof chunk.type !== 'string') throw fault('INVALID_STREAM_CHUNK')
      if (complete && chunk.type !== 'usage') throw fault('DATA_AFTER_FINISH')
      if (chunk.type.startsWith('tool-')) throw fault('UNEXPECTED_TOOL_OUTPUT')
      if (chunk.type === 'text-delta' || chunk.type === 'reasoning-delta') {
        if (typeof chunk.text !== 'string') throw fault('INVALID_TEXT_DELTA')
        const elapsed = performance.now() - dispatch
        const bytes = Buffer.byteLength(chunk.text, 'utf8')
        if (chunk.type === 'text-delta') {
          if (bytes && receipt.ttft_text_ms === null) receipt.ttft_text_ms = elapsed
          receipt.text_bytes += bytes
          if (receipt.text_bytes > maxTextBytes) throw fault('TEXT_BYTE_LIMIT')
          text += chunk.text
        } else {
          if (bytes && receipt.first_reasoning_ms === null) receipt.first_reasoning_ms = elapsed
          reasoningBytes += bytes
          if (reasoningBytes > maxReasoningBytes) throw fault('REASONING_BYTE_LIMIT')
          receipt.reasoning_characters += [...chunk.text].length
        }
      } else if (chunk.type === 'usage') {
        usageBytes += Buffer.byteLength(JSON.stringify(chunk.usage ?? chunk), 'utf8')
        if (usageBytes > maxUsageBytes || receipt.usage_chunks.length >= 64) throw fault('USAGE_BYTE_LIMIT')
        receipt.usage_chunks.push(structuredClone(chunk.usage ?? chunk))
        receipt.usage_status = 'reported_raw_not_assumed_token_schema'
      } else if (chunk.type === 'finish') {
        receipt.finish_kind = chunk.reason?.kind ?? null
        if (receipt.finish_kind === 'aborted') receipt.upstream_cancel_confirmed = true
        if (receipt.finish_kind !== 'stop') throw fault('NATIVE_FINISH_' + String(receipt.finish_kind).toUpperCase())
        complete = true
      }
    }
    if (!complete) throw fault('MISSING_FINISH')
    if (!text.trim()) throw fault('EMPTY_TRANSLATION')
    receipt.total_ms = performance.now() - start
    return { text, receipt }
  } catch (error) {
    receipt.cancel_requested = true
    controller.abort(error)
    receipt.total_ms = performance.now() - start
    if (iterator?.return) {
      try { Promise.resolve(iterator.return()).catch(() => {}) }
      catch { receipt.cleanup_error = true }
    }
    const wrapped = fault(error?.code || 'NATIVE_CALL_FAILED')
    wrapped.receipt = receipt
    throw wrapped
  } finally {
    clearTimeout(timer)
    signal?.removeEventListener('abort', forwardAbort)
  }
}
