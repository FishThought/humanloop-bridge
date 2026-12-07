import http from 'node:http'
import { checkRuntimeHandshake } from './build-identity.js'
import { randomUUID } from 'node:crypto'

export function parseHlCommand(rawInput) {
  const input = String(rawInput || '').trim()
  if (!input) return { verb: 'status', value: '' }
  const match = input.match(/^(\S+)(?:\s+([\s\S]*))?$/)
  return {
    verb: match ? match[1].toLowerCase() : 'status',
    value: match && match[2] ? match[2].trim() : '',
  }
}

export function createHostRuntime(ctx, { host, port, namespace = 'desktop', uiUrl = null, token, log = () => {} }) {
  const records = new Map()
  const calls = new WeakMap()
  const registering = new WeakMap()
  const pendingAttachments = new Map()
  const runtimeId = randomUUID()
  const uiBase = String(uiUrl || process.env.HLB_UI_URL || `http://${host}:${port}`).replace(/\/+$/, '')
  let disposed = false
  let listLiveAgents = null
  let handshakePromise = null
  function json(method, path, body) {
    return new Promise((resolve, reject) => {
      const raw = body === undefined ? null : Buffer.from(JSON.stringify(body))
      const headers = { ...(token() ? { 'X-HLB-Token': token() } : {}), ...(raw ? { 'Content-Type': 'application/json', 'Content-Length': raw.length } : {}) }
      const req = http.request({ host, port, path, method, headers, timeout: 4000 }, res => {
        let data = ''
        res.setEncoding('utf8')
        res.on('data', chunk => { data += chunk; if (data.length > 256000) req.destroy(new Error('runtime response too large')) })
        res.on('end', () => {
          try { if (res.statusCode < 200 || res.statusCode >= 300) throw new Error(`HTTP ${res.statusCode}: ${data}`); resolve(JSON.parse(data)) } catch (e) { reject(e) }
        })
      })
      req.on('timeout', () => req.destroy(new Error('HumanLoop runtime timeout')))
      req.on('error', reject)
      if (raw) req.write(raw)
      req.end()
    })
  }
  const identity = agent => {
    const s = agent?.session
    return { external_session_id: s?.id || s?.header?.id, workspace_dir: s?.cwd || s?.header?.cwd, namespace }
  }
  const busy = agent => agent?.status === 'running' || agent?.status?.status === 'running'
  function apply(record, state) {
    record.state = state
    record.seen = Date.now()
    const observed = state.mode === 'active' || state.mode === 'closing' || (state.mode === 'pending' && !busy(record.agent))
    if (!observed) {
      for (const fn of record.disposers.splice(0)) if (typeof fn === 'function') fn()
      record.installed = false
      return
    }
    if (record.installed) return
    const prompt = record.agent?.ctx?.systemPrompt
    if (!prompt?.section || !prompt?.context) throw new Error('Agent-scoped systemPrompt service unavailable; task activation not acknowledged')
    record.disposers.push(prompt.section({ name: 'humanloop:task-policy', order: 130, interpolate: false,
      text: '仅当前HumanLoop观测任务受控。先提交主计划并等待人工审批；每窗口不超过max_steps步，进度按步骤ID自报。规划步骤title和检查点title必须言简意赅（6-16字短语），禁止把长段落或文件清单塞进title。控制工具必须携带session_id、run_id、epoch。若hl_wait_decision返回parked=true，立刻结束本轮且仅简短回复「等待操作员在HumanLoop审批」，禁止继续轮询；操作员审批后系统会自动唤醒。若收到closing或task_stop，禁止调用任何工具、禁止解释，仅固定回复「观测任务已停止」。inactive不要求规划。' }))
    record.disposers.push(prompt.context({ name: 'humanloop:task-state', order: 130, interpolate: false,
      text: () => JSON.stringify({ mode: record.state.mode, ...record.state.workflow }) }))
    record.installed = true
  }
  async function sync(record) {
    if (disposed || record.closed) return
    if (record.syncing) return record.syncing
    record.syncing = (async () => {
      for(let retry=0;retry<3;retry++) {
        const state = await json('GET', `/api/hosts/${record.key}/binding`)
        apply(record, state)
        try {
          const acknowledged = await json('POST', `/api/hosts/${record.key}/ack`, { revision: state.host.binding_revision, busy: busy(record.agent), runtime_id: runtimeId })
          apply(record, acknowledged)
          if(acknowledged.host.applied_revision!==acknowledged.host.binding_revision)continue
          await deliver(record)
          return acknowledged
        } catch(e) { if(!String(e.message).includes('stale host acknowledgement')||retry===2)throw e }
      }
    })().finally(() => { record.syncing = null })
    return record.syncing
  }
  async function deliver(record) {
    if (record.closed || record.state.mode !== 'active' || busy(record.agent)) return
    const { delivery: d } = await json('POST', '/api/runtime/delivery', { host_key: record.key, runtime_id: runtimeId })
    if (!d) return
    const extraAttachments = pendingAttachments.get(d.delivery_id) || []
    let status = 'uncertain', error
    try {
      const binding = await json('GET', `/api/hosts/${record.key}/binding`)
      apply(record, binding)
      if (binding.mode !== 'active' || binding.host.active_run_id !== d.run_id) {
        status = 'cancelled'
      } else {
        if (typeof record.agent.followup !== 'function') throw new Error('Agent.followup is unavailable')
        // Stable identity is retained in the native durable inbox, not a synthetic assistant reply.
        const blocks = [...extraAttachments, Object.freeze({ type: 'text', text: d.text })]
        const message = Object.freeze({
          id: d.delivery_id,
          role: 'user',
          source: Object.freeze({ kind: 'user' }),
          content: Object.freeze(blocks),
        })
        await record.agent.followup(message)
        status = 'delivered'
      }
    } catch (e) { error = String(e.message || e); log('warn', 'task delivery uncertain: ' + error) }
    finally { pendingAttachments.delete(d.delivery_id) }
    // Retry the receipt only, never replay followup after an uncertain outcome.
    for (let i=0;i<3;i++) {
      try { await json('POST', '/api/runtime/delivery', {host_key:record.key,runtime_id:runtimeId,delivery_id:d.delivery_id,status,error}); return }
      catch (e) { if(i===2)log('warn','delivery receipt pending reconciliation: '+String(e)) }
    }
  }
  function stream(record) {
    if (disposed || record.closed) return
    const req = http.get({ host, port, path: `/api/hosts/${record.key}/events?after=${record.cursor || 0}`, headers: token() ? { 'X-HLB-Token': token() } : {}, timeout: 35000 }, res => {
      if (res.statusCode !== 200) { res.resume(); req.destroy(); return }
      res.setEncoding('utf8'); let buffer = ''
      res.on('data', chunk => {
        buffer += chunk
        if (buffer.length > 256000) { req.destroy(); return }
        let end
        while ((end = buffer.indexOf('\n\n')) >= 0) {
          const frame = buffer.slice(0, end); buffer = buffer.slice(end + 2)
          const id = frame.split('\n').find(x => x.startsWith('id:'))
          if (id) record.cursor = Number(id.slice(3)) || 0
          const data = frame.split('\n').find(x => x.startsWith('data:'))
          if (data) {
            try { apply(record, JSON.parse(data.slice(5))); sync(record).catch(e => log('warn', String(e))) } catch (e) { log('warn', String(e)); req.destroy() }
          }
        }
      })
    })
    record.request = req
    req.on('timeout', () => req.destroy())
    req.on('error', e => log('warn', 'host stream: ' + String(e.message)))
    req.on('close', () => { if (!disposed && !record.closed) { record.retry = setTimeout(() => stream(record), 1500); record.retry.unref?.() } })
  }
  async function ensure(agent) {
    const i = identity(agent)
    if (!i.external_session_id) throw new Error('dsh session identity is missing')
    let record = records.get(agent)
    if (!record) {
      if (registering.has(agent)) return registering.get(agent)
      const pending = (async () => {
      if (!handshakePromise) handshakePromise = json('GET', '/api/health').then(h => {
        const result = checkRuntimeHandshake(h)
        if (!result.compatible) throw new Error(result.code + ': reload the coherent Bridge release; legacy hooks are disabled')
        return result
      }).catch(e => { handshakePromise = null; throw e })
      await handshakePromise
      const r = await json('POST', '/api/hosts', i)
      record = { agent, key: r.host.host_key, disposers: [], installed: false, state: null }
      records.set(agent, record)
      // A failed first acknowledgement must not skip the reconnecting SSE lane.
      try { await sync(record) } finally { if (!disposed && !record.closed) stream(record) }
      return record
      })().finally(() => registering.delete(agent))
      registering.set(agent,pending)
      return pending
    }
    return record
  }
  function close(record) {
    record.closed = true; record.request?.destroy(); clearTimeout(record.retry)
    for (const fn of record.disposers.splice(0)) if (typeof fn === 'function') fn()
    records.delete(record.agent)
  }
  async function onHostAborted(record) {
    if (disposed || record.closed) return
    const b = await json('GET', `/api/hosts/${record.key}/binding`)
    apply(record, b)
    const tid = b.host?.active_task_id
    if (b.mode !== 'active' || !tid || !b.host?.active_run_id) return
    await json('POST', `/api/tasks/${encodeURIComponent(tid)}/actions`, {
      action: 'stop',
      request_id: 'host-abort-' + randomUUID(),
      expected_binding_revision: b.host.binding_revision,
      expected_epoch: b.host.activation_epoch, expected_run_id: b.host.active_run_id,
    })
    await sync(record)
  }
  ctx.on('agent/created', async ({ agent }) => {
    if (!agent) return
    try { await ensure(agent) } catch (e) { log('warn', 'humanloop host attach deferred: ' + String(e)) }
  })
  ctx.on('agent/pre-step', async ({ agent, signal }, next) => {
    if (agent) {
      try {
        const record = await ensure(agent)
        await sync(record)
        if (signal && typeof signal.addEventListener === 'function') {
          record.abortWatched = record.abortWatched || new WeakSet()
          if (!record.abortWatched.has(signal)) {
            record.abortWatched.add(signal)
            signal.addEventListener('abort', () => {
              onHostAborted(record).catch(e => log('warn', 'humanloop host abort sync: ' + String(e)))
            }, { once: true })
          }
        }
      } catch (e) { log('warn', 'humanloop pre-step sync deferred: ' + String(e)) }
    }
    return next()
  })
  ctx.on('agent/status', ({ agent }) => { if (agent) ensure(agent).then(r => sync(r)).catch(e => log('warn', String(e))) })
  ctx.on('agent/disposed', ({ agent }) => { const r = records.get(agent); if (r) close(r) })
  function discoverLiveAgents() {
    if (disposed || !listLiveAgents) return
    try {
      // list() inventories already loaded instances; never open an archived session.
      for (const agent of listLiveAgents()) ensure(agent).catch(e => log('warn', 'host rediscovery: '+String(e)))
    } catch(e) { log('warn','live agent inventory: '+String(e)) }
  }
  const heartbeat = setInterval(() => {
    discoverLiveAgents()
    for (const r of records.values()) sync(r).catch(e => log('warn', String(e)))
  }, 5000)
  heartbeat.unref?.()
  ctx.effect?.(() => () => { disposed = true; clearInterval(heartbeat); pendingAttachments.clear(); for (const r of [...records.values()]) close(r) })
  ctx.inject?.(['agents'], scope => {
    listLiveAgents = () => scope.agents.list()
    discoverLiveAgents()
    scope.effect?.(() => () => { listLiveAgents = null })
  })
  const taskUrl = tid => `${uiBase}/?session=${encodeURIComponent(tid)}`
  const deliveryLabel = d => {
    if (!d) return '无待投递目标'
    const map = {
      queued: '目标等待宿主空闲与规则同步后投递',
      dispatching: '目标投递中（不会自动重发）',
      delivered: '目标已投递至 dsh，等待模型规划',
      uncertain: `目标投递结果未确认${d.error ? `（${d.error}）` : ''}，请核对 dsh 对话；不会自动重发`,
      cancelled: '启动目标已取消',
    }
    return map[d.status] || d.status
  }
  const modeLabel = b => {
    if (b.mode === 'active') return `已接入观测 · ${b.workflow?.phase || 'awaiting_plan'}`
    if (b.mode === 'pending') return '等待当前执行边界（尚未接入）'
    if (b.mode === 'closing') return '正在退出观测（等待宿主空闲边界）'
    return '自由聊天中（无活跃观测任务）'
  }
  const checkAborted = signal => {
    if (signal?.aborted) throw new Error('命令已取消；如任务已提交，请运行 /hl status 查看当前状态')
  }
  ctx.inject?.(['commands'], scope => {
    try {
      const dispose = scope.commands.register({
        name: 'hl',
        description: 'HumanLoop 观测任务：创建、启动、挂起、恢复与结束',
        input: {
          hint: 'start <目标> | create <目标> | status [任务ID] | pause | suspend | resume <任务ID> | finish | stop | help',
          attachments: true,
        },
        handler: async ({ agent, rawInput, commandId, attachments = [], signal }) => {
          try {
            checkAborted(signal)
            const { verb, value } = parseHlCommand(rawInput)
            const validVerbs = ['status', 'help', 'start', 'create', 'pause', 'suspend', 'resume', 'finish', 'stop']
            if (!validVerbs.includes(verb)) {
              return { kind: 'error', text: `HumanLoop：未知子命令「${verb}」，请使用 /hl help 查看用法。` }
            }
            if (Array.isArray(attachments) && attachments.length > 0 && verb !== 'start') {
              return { kind: 'error', text: 'HumanLoop：附件仅支持随 /hl start <目标> 发送。' }
            }
            if (verb === 'help') {
              return {
                kind: 'success',
                text: [
                  'HumanLoop 命令用法：',
                  '/hl 或 /hl status [任务ID]：查看当前或指定历史任务状态（只读，不激活）',
                  '/hl start <目标>：新建并启动观测任务（支持附带图片/文件附件）',
                  '/hl create <目标>：仅保存草稿任务，不占用宿主',
                  '/hl pause：请求当前任务断点（不强杀运行中的工具）',
                  '/hl suspend：挂起当前任务并释放回自由聊天',
                  '/hl resume <任务ID>：恢复挂起或草稿任务',
                  '/hl finish：标记当前任务完成并释放宿主',
                  '/hl stop：退出当前观测（不标记为完成，不影响原生 /goal）',
                  '审批与主计划查看请在网页完成。',
                ].join('\n'),
              }
            }
            const record = await ensure(agent)
            checkAborted(signal)
            if (verb === 'status') {
              if (value) {
                const detail = await json('GET', '/api/tasks/' + encodeURIComponent(value))
                const s = detail.task
                const lifeMap = { draft: '草稿未启动', open: '进行中/待处理', suspended: '已挂起', completed: '已完成（只读）', stopped: '已退出观测（只读）' }
                const parts = [
                  `任务 ${s.task_id}（${s.title}）`,
                  `状态：${lifeMap[s.lifecycle] || s.lifecycle} · 阶段：${s.workflow?.phase || '无主计划'}`,
                ]
                if (s.task?.delivery) parts.push(`投递：${deliveryLabel(s.task.delivery)}`)
                parts.push(`网页：${taskUrl(s.task_id)}`)
                return { kind: 'success', text: parts.join('\n') }
              }
              const b = await sync(record)
              const tid = b.host.active_task_id || b.host.pending_task_id
              if (!tid) return { kind: 'success', text: '自由聊天中，当前没有活跃观测任务。' }
              const detail = await json('GET', '/api/tasks/' + encodeURIComponent(tid))
              const parts = [
                `当前任务 ${tid}（${b.task?.title || tid}）`,
                `状态：${modeLabel(b)}`,
              ]
              if (detail.task?.task?.delivery) parts.push(`投递：${deliveryLabel(detail.task.task.delivery)}`)
              parts.push(`网页：${taskUrl(tid)}`)
              return { kind: 'success', text: parts.join('\n') }
            }
            const request_id = 'hl-' + (commandId || randomUUID())
            if (commandId) {
              try {
                const prior = await json('GET', '/api/operations/' + encodeURIComponent(request_id))
                const extra = prior.delivery ? ` · ${deliveryLabel(prior.delivery)}` : ''
                return { kind: 'success', text: `请求已处理 · ${prior.task_id}（${prior.operation_state || 'applied'}）${extra} · ${taskUrl(prior.task_id)}` }
              } catch (e) { if (!String(e.message).startsWith('HTTP 404:')) throw e }
            }
            checkAborted(signal)
            let b = await sync(record)
            let tid = b.host.active_task_id || b.host.pending_task_id
            let createdDeliveryId = null
            if (verb === 'start' || verb === 'create') {
              if (!value) throw new Error('请填写任务目标，例如：/hl start 排查构建失败原因')
              if (verb === 'start' && tid) {
                throw new Error(`当前会话已有任务 ${tid}（${b.task?.title || tid}，${modeLabel(b)}）。请先运行 /hl status、/hl suspend 或 /hl stop。`)
              }
              const firstLine = (value.split(/\r?\n/).find(line => line.trim()) || value).trim()
              const r = await json('POST', '/api/tasks', {
                host_key: record.key,
                title: firstLine.slice(0, 200),
                objective: value,
                request_id,
                expected_binding_revision: b.host.binding_revision,
                activate: verb === 'start',
                launch: verb === 'start',
              })
              tid = r.task_id
              createdDeliveryId = r.delivery?.delivery_id || null
              if (createdDeliveryId && Array.isArray(attachments) && attachments.length > 0) {
                pendingAttachments.set(createdDeliveryId, [...attachments])
              }
            } else if (verb === 'resume') {
              if (!value) throw new Error('请填写完整任务 ID，例如：/hl resume hl-xxxx')
              if (tid) {
                throw new Error(`当前会话已有任务 ${tid}（${modeLabel(b)}），无法直接恢复 ${value}。请先挂起或结束当前任务。`)
              }
              const info = await json('GET', '/api/tasks/' + encodeURIComponent(value))
              if (info.task.host_key !== record.key) throw new Error('该任务不属于当前 dsh 会话')
              const action = info.task.lifecycle === 'draft' ? 'start' : 'resume'
              await json('POST', `/api/tasks/${encodeURIComponent(value)}/actions`, {
                action,
                request_id,
                expected_binding_revision: b.host.binding_revision,
                expected_epoch: b.host.activation_epoch, expected_run_id: b.host.active_run_id,
              })
              tid = value
            } else if (['pause', 'suspend', 'finish', 'stop'].includes(verb)) {
              if (!tid) throw new Error('当前没有活跃观测任务')
              await json('POST', `/api/tasks/${encodeURIComponent(tid)}/actions`, {
                action: verb,
                request_id,
                expected_binding_revision: b.host.binding_revision,
                expected_epoch: b.host.activation_epoch, expected_run_id: b.host.active_run_id,
              })
            }
            const after = await sync(record)
            const detail = await json('GET', '/api/tasks/' + encodeURIComponent(tid))
            const delivery = detail.task?.task?.delivery
            if (verb === 'create') {
              return { kind: 'success', text: `已创建草稿任务 ${tid}（尚未占用宿主，dsh 仍为自由聊天）。\n可运行 /hl resume ${tid} 或在网页点击「启动任务」启动。\n网页：${taskUrl(tid)}` }
            }
            if (verb === 'start') {
              if (after.mode === 'pending') {
                return { kind: 'success', text: `${tid} 已创建，正在等待当前执行边界；宿主空闲后自动接入并投递目标。\n网页：${taskUrl(tid)}` }
              }
              if (delivery?.status === 'delivered') {
                return { kind: 'success', text: `${tid} 已接入观测，目标已投递至 dsh，等待模型规划。\n网页：${taskUrl(tid)}` }
              }
              if (delivery?.status === 'uncertain') {
                return { kind: 'success', text: `${tid} 已创建，但${deliveryLabel(delivery)}。\n网页：${taskUrl(tid)}` }
              }
              return { kind: 'success', text: `${tid} 已受理（${modeLabel(after)}；${deliveryLabel(delivery)}）。\n网页：${taskUrl(tid)}` }
            }
            if (verb === 'resume') {
              const baselineNote = detail.task?.task?.baseline_changed ? ' 工作区基线已变化，需重新提交修订计划复核。' : ''
              return { kind: 'success', text: `${tid} 恢复请求已受理（${modeLabel(after)}；${deliveryLabel(delivery)}）。${baselineNote}\n网页：${taskUrl(tid)}` }
            }
            if (verb === 'pause') {
              return { kind: 'success', text: `已请求 ${tid} 断点；正在运行的工具不会被强杀，控制权仍保留。\n网页：${taskUrl(tid)}` }
            }
            if (verb === 'suspend') {
              const released = after.mode === 'inactive'
              return { kind: 'success', text: released ? `已挂起 ${tid}，宿主已恢复自由聊天（后续可用 /hl resume ${tid} 恢复）。\n网页：${taskUrl(tid)}` : `正在挂起 ${tid}，等待当前执行边界完成后释放自由聊天。\n网页：${taskUrl(tid)}` }
            }
            if (verb === 'finish') {
              const released = after.mode === 'inactive'
              return { kind: 'success', text: released ? `已将 ${tid} 标记为完成（历史只读），宿主已恢复自由聊天。\n网页：${taskUrl(tid)}` : `正在收尾 ${tid}，等待当前执行边界完成后标记完成。\n网页：${taskUrl(tid)}` }
            }
            const released = after.mode === 'inactive'
            return { kind: 'success', text: released ? `已退出 ${tid} 观测（未标记为完成，不影响原生 /goal 或后台进程）。\n网页：${taskUrl(tid)}` : `正在退出 ${tid} 观测，等待当前执行边界（不会强杀工具或清除原生 /goal）。\n网页：${taskUrl(tid)}` }
          } catch (e) {
            return { kind: 'error', text: 'HumanLoop：' + String(e.message || e) }
          }
        },
      })
      if (typeof dispose === 'function') {
        scope.effect?.(() => () => dispose())
      }
    } catch (e) {
      log('warn', 'failed to register /hl command: ' + String(e?.message || e))
    }
  })
  return {
    async pre(exec) {
      const record = await ensure(exec.agent)
      const native = exec.callId
      const callId = calls.get(exec)?.call_id || native || randomUUID()
      // Retain the generated ID even when admission's HTTP response is lost.
      calls.set(exec, { record, call_id: callId, host_key: record.key, admitted: false })
      const result = await json('POST', '/api/runtime/pre', { ...identity(exec.agent), tool_name: exec.name, tool_input: exec.arguments,
        call_id: callId, dsh_call_id: native || null, correlation: native ? 'native' : 'plugin-generated' })
      calls.set(exec, { record, call_id: callId, host_key: record.key, admitted: result.allow })
      return result
    },
    async post(exec, result) {
      const call = calls.get(exec)
      if (!call?.admitted) return
      await json('POST', '/api/runtime/post', { host_key: call.host_key, call_id: call.call_id, tool_response: result })
      call.post_completed = true // WeakMap lifetime follows exec; keep its ID stable on retries.
    },
  }
}
