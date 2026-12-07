/**
 * Zero-dependency ESM Cordis plugin wrapper for DeepSeek Harness (dsh).
 * Automatically starts the local HumanLoop Bridge server alongside dsh and cleans up on dispose.
 */

import { checkRuntimeHandshake, loadedPluginIdentity } from './build-identity.js'
import { createHostRuntime } from './host-runtime.js'
import { registerTranslatorLab } from './translator-lab-bridge.js'
import { registerAssistantJobs } from './assistant-job-bridge.js'
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const PKG_ROOT = path.resolve(__dirname, '..')
const PKG_VERSION = (() => {
  try {
    return JSON.parse(fs.readFileSync(path.join(PKG_ROOT, 'package.json'), 'utf8')).version || 'unknown'
  } catch (_) {
    return 'unknown'
  }
})()

export const name = 'humanloop-bridge'
export const inject = []

function findPython(explicitPython) {
  const candidates = []
  if (explicitPython) candidates.push([explicitPython, []])
  if (process.env.HLB_PYTHON) candidates.push([process.env.HLB_PYTHON, []])
  if (process.platform === 'win32') {
    candidates.push(['python', []], ['py', ['-3']], ['python3', []])
  } else {
    candidates.push(['python3', []], ['python', []])
  }
  for (const [cmd, prefixArgs] of candidates) {
    try {
      const probe = spawnSync(cmd, [...prefixArgs, '--version'], {
        stdio: 'ignore',
        timeout: 4000,
      })
      if (probe.status === 0) return { cmd, prefixArgs }
    } catch (_) {
      // try next candidate
    }
  }
  return null
}

function checkHealth(host, port) {
  return new Promise((resolve) => {
    const req = http.get({ host, port, path: '/api/health', timeout: 1200 }, (res) => {
      let body = ''
      res.setEncoding('utf8')
      res.on('data', (chunk) => {
        if (body.length < 4096) body += chunk
      })
      res.on('end', () => {
        if (res.statusCode !== 200) {
          resolve({ ok: false, version: null })
          return
        }
        try {
          const parsed = JSON.parse(body)
          resolve({ ...parsed, ok: parsed?.ok === true, version: parsed?.version || null })
        } catch (_) {
          resolve({ ok: false, version: null })
        }
      })
    })
    req.on('error', () => resolve({ ok: false, version: null }))
    req.on('timeout', () => {
      req.destroy()
      resolve({ ok: false, version: null })
    })
  })
}

function readAuthToken(dataDir, noAuth) {
  if (noAuth) return null
  if (process.env.HLB_TOKEN && process.env.HLB_TOKEN.trim()) {
    return process.env.HLB_TOKEN.trim()
  }
  try {
    const tokenPath = path.join(dataDir, 'auth.token')
    if (fs.existsSync(tokenPath)) {
      const val = fs.readFileSync(tokenPath, 'utf8').trim()
      if (val) return val
    }
  } catch (_) {}
  return null
}

function postBridgeJson(host, port, endpoint, payload, token, timeoutMs = 2500) {
  return new Promise((resolve) => {
    const raw = Buffer.from(JSON.stringify(payload), 'utf8')
    const headers = {
      'Content-Type': 'application/json',
      'Content-Length': String(raw.length),
    }
    if (token) headers['X-HLB-Token'] = token
    const req = http.request(
      { host, port, path: endpoint, method: 'POST', headers, timeout: timeoutMs },
      (res) => {
        let body = ''
        res.setEncoding('utf8')
        res.on('data', (chunk) => {
          if (body.length < 32768) body += chunk
        })
        res.on('end', () => {
          if (res.statusCode < 200 || res.statusCode >= 300) {
            resolve(null)
            return
          }
          try {
            resolve(body ? JSON.parse(body) : {})
          } catch (_) {
            resolve(null)
          }
        })
      },
    )
    req.on('error', () => resolve(null))
    req.on('timeout', () => {
      req.destroy()
      resolve(null)
    })
    req.write(raw)
    req.end()
  })
}

function extractExecContext(exec) {
  const session = exec?.agent?.session
  const extSessionId = session?.id || session?.header?.id || null
  const workspaceDir = session?.cwd || session?.header?.cwd || exec?.cwd || null
  return {
    tool_name: String(exec?.name || ''),
    tool_input: exec?.arguments ?? null,
    external_session_id: extSessionId ? String(extSessionId) : null,
    workspace_dir: workspaceDir ? String(workspaceDir) : null,
  }
}

export function summarizeToolResult(result) {
  if (result == null) return null
  const native = typeof result === 'object' ? result : {}
  const content = Array.isArray(native.content)
    ? native.content.map(item => (item && typeof item === 'object' ? String(item.text ?? '') : String(item ?? ''))).filter(Boolean).join('\n')
    : typeof native.content === 'string' ? native.content : ''
  const text = typeof result !== 'object' ? String(result)
    : [typeof native.output === 'string' ? native.output : '', content].filter(Boolean).join('\n')
  const bytes = Buffer.from(text, 'utf8')
  const limit = 64 * 1024
  const clip = (value, budget, tail = false) => {
    if (value.length <= budget) return value.toString('utf8')
    let at = tail ? value.length - budget : budget
    if (tail) { while ((value[at] & 0xc0) === 0x80) at++ }
    else { while ((value[at] & 0xc0) === 0x80) at-- }
    return (tail ? value.subarray(at) : value.subarray(0, at)).toString('utf8')
  }
  const marker = '\n[HumanLoop: output truncated; middle omitted]\n'
  const budget = Math.floor((limit - Buffer.byteLength(marker)) / 2)
  const truncated = bytes.length > limit || (Object.hasOwn(native, 'truncated') && native.truncated !== false)
  // Scan the complete received text before bounding it; never hide middle failures.
  const failureMarkers = ['FAILED', 'ERROR', 'FAIL:', 'Traceback'].filter(value =>
    value === 'FAILED' || value === 'ERROR' ? new RegExp(`\\b${value}\\b`, 'i').test(text) : text.includes(value))
  const err = typeof native.error === 'string' ? native.error : native.error && typeof native.error === 'object' ? String(native.error.message || '') : ''
  const errBytes = Buffer.from(err, 'utf8')
  return {
    isError: Boolean(native.isError),
    ...(err ? { error: clip(errBytes, 2048) } : {}),
    ...(Object.hasOwn(native, 'exitCode') ? { exitCode: native.exitCode } : {}),
    ...(Object.hasOwn(native, 'exit_code') ? { exit_code: native.exit_code } : {}),
    content: bytes.length > limit ? clip(bytes, budget) + marker + clip(bytes, budget, true) : text,
    truncated: truncated || errBytes.length > 2048,
    original_text_bytes: bytes.length,
    failure_markers: failureMarkers,
  }
}

export function apply(ctx, config = {}) {
  const host = String(config.host || process.env.HLB_HOST || '127.0.0.1')
  const port = Number(config.port || process.env.HLB_PORT || 8777)
  const autoStart = config.autoStart !== false
  const isLoopback = host === '127.0.0.1' || host === 'localhost'
  const noAuth = Boolean(config.localLoopbackNoAuth) && isLoopback
  const dataDir = String(
    config.dataDir ||
      process.env.HLB_DATA_DIR ||
      path.join(os.homedir(), '.humanloop-bridge', 'runtime'),
  )

  const log = (level, msg) => {
    try {
      if (ctx?.logger && typeof ctx.logger === 'function') {
        const logger = ctx.logger(name)
        if (logger && typeof logger[level] === 'function') {
          logger[level](msg)
          return
        }
      }
    } catch (_) {}
    if (level === 'error') console.error(`[${name}] ${msg}`)
    else console.log(`[${name}] ${msg}`)
  }

  registerTranslatorLab(ctx, config, log)
  registerAssistantJobs(ctx, { directory: path.join(dataDir, 'assistant-jobs'), enabled: config.assistantJobsBridge !== false }, log)
  const promptBindings = new WeakMap()
  const managedAgents = new WeakSet()
  const nativeToolHook = config.nativeToolHook !== false
  const hostRuntime = nativeToolHook && typeof ctx?.on === 'function' && config.taskRuntime !== false ? createHostRuntime(ctx, { host, port, namespace: config.hostNamespace || 'desktop', uiUrl: config.uiUrl || `http://${host}:${port}`, token: () => readAuthToken(dataDir, noAuth), log }) : null
  const failClosed = Boolean(config.failClosed)

  if (nativeToolHook && ctx && typeof ctx.on === 'function') {
    ctx.on('tools/pre-execute', async (exec, next) => {
      if (!exec || !exec.agent) {
        return next()
      }
      if (hostRuntime) {
        try {
          const pre = await hostRuntime.pre(exec)
          if (pre.conclude_turn && typeof exec.concludeTurn === 'function') exec.concludeTurn()
          return pre.allow ? next() : { kind: 'deny', reason: pre.reason || 'HumanLoop task gate', info: { name: 'HumanLoopBreakpointError', code: 'HUMANLOOP_BREAKPOINT' } }
        } catch (e) {
          return { kind: 'deny', reason: 'HumanLoop task binding is unknown: '+String(e.message || e), info: { name: 'HumanLoopBridgeError', code: 'HUMANLOOP_UNREACHABLE' } }
        }
      }
      const base = extractExecContext(exec)
      const token = readAuthToken(dataDir, noAuth)
      const pre = await postBridgeJson(
        host,
        port,
        '/api/hooks/pre',
        { ...base, hook_event_name: 'dsh:tools/pre-execute' },
        token,
      )
      if (pre?.workflow) managedAgents.add(exec.agent)
      if (pre?.workflow && exec.agent?.ctx) {
        try {
          const prompt = exec.agent.ctx.systemPrompt
          if (prompt?.section && prompt?.context) {
            const previous = promptBindings.get(exec.agent)
            if (previous) { for (const dispose of previous) if (typeof dispose === 'function') dispose() }
            const state = JSON.stringify(pre.workflow)
            const policy = prompt.section({ name: 'humanloop:planning', order: 130, interpolate: false,
              text: '此会话由 HumanLoop 管理。动手前必须提交并获得主计划审批；每个窗口最多配置的步骤数。只维护一份主计划，使用稳定步骤ID。进展按模型自报填写，可跨多步。人工暂停和复核期间不得执行任务工具。读取 hl_progress 获取当前状态及指导。' })
            const context = prompt.context({ name: 'humanloop:state', order: 130, required: true, interpolate: false, text: state })
            promptBindings.set(exec.agent, [policy, context])
          }
        } catch (err) { log('warn', 'session prompt contribution unavailable: ' + String(err?.message || err)) }
      }
      if (pre === null && (failClosed || managedAgents.has(exec.agent))) {
        return {
          kind: 'deny',
          reason: 'HumanLoop Bridge 不可达（fail-closed 模式），已阻止工具执行。',
          info: { name: 'HumanLoopBridgeError', code: 'HUMANLOOP_UNREACHABLE' },
        }
      }
      if (pre && (pre.allow === false || pre.decision === 'block')) {
        const reason = pre.reason || 'HumanLoop 断点已触发，请先调用 hl_checkpoint。'
        return {
          kind: 'deny',
          reason,
          info: { name: 'HumanLoopBreakpointError', code: 'HUMANLOOP_BREAKPOINT' },
        }
      }
      return next()
    })

    ctx.on('tools/result', (exec, result) => {
      if (!exec || !exec.agent) {
        return
      }
      const errCode = result?.error?.info?.code
      if (errCode === 'HUMANLOOP_BREAKPOINT' || errCode === 'HUMANLOOP_UNREACHABLE') {
        return
      }
      if (hostRuntime) {
        const summary = summarizeToolResult(result)
        const send = (remaining) => hostRuntime.post(exec, summary).catch(e => {
          log('warn', 'task result pending: '+String(e))
          if (remaining > 0) { const timer=setTimeout(()=>send(remaining-1),1000); timer.unref?.() }
        })
        void send(5)
        return
      }
      const base = extractExecContext(exec)
      const token = readAuthToken(dataDir, noAuth)
      void postBridgeJson(
        host,
        port,
        '/api/hooks/post',
        {
          ...base,
          tool_response: summarizeToolResult(result),
          hook_event_name: 'dsh:tools/result',
        },
        token,
      )
    })

    log('info', 'registered native dsh tools/pre-execute & tools/result hooks')
  }

  if (!autoStart) {
    log('info', `autoStart disabled; expecting external server at http://${host}:${port}`)
    return
  }

  let child = null
  let disposed = false

  const stopChild = () => {
    disposed = true
    if (child && !child.killed) {
      try {
        child.kill('SIGTERM')
      } catch (_) {}
      child = null
    }
  }

  if (ctx && typeof ctx.effect === 'function') {
    ctx.effect(() => stopChild)
  } else if (ctx && typeof ctx.on === 'function') {
    ctx.on('dispose', stopChild)
  }

  ;(async () => {
    try {
      const health = await checkHealth(host, port)
      if (health.ok || disposed) {
        if (health.ok) {
          const handshake = checkRuntimeHandshake(health)
          log(handshake.compatible ? 'info' : 'warn', JSON.stringify({ event: 'humanloop-runtime-handshake', plugin: loadedPluginIdentity(), backend: health.build || null, handshake }))
          if (!handshake.compatible || !handshake.same_backend || !handshake.same_plugin) {
            log(
              'warn',
              `reusing running HumanLoop Bridge v${health.version} at http://${host}:${port} (plugin is v${PKG_VERSION}; stop old python process and restart dsh to upgrade)`,
            )
          } else {
            log('info', `reusing running HumanLoop Bridge at http://${host}:${port}`)
          }
        }
        return
      }

      const py = findPython(config.python)
      if (!py) {
        log('error', 'Python 3.8+ not found in PATH; install Python or set HLB_PYTHON to start HumanLoop Bridge.')
        return
      }

      const serverPy = path.join(PKG_ROOT, 'server.py')
      fs.mkdirSync(dataDir, { recursive: true })
      const logPath = path.join(dataDir, 'server.log')
      const logFd = fs.openSync(logPath, 'a')

      const args = [
        ...py.prefixArgs,
        serverPy,
        '--host',
        host,
        '--port',
        String(port),
        '--data-dir',
        dataDir,
      ]
      if (noAuth) args.push('--no-auth')
      if (config.readerSourcesConfig) args.push('--reader-sources-config', path.resolve(String(config.readerSourcesConfig)))

      child = spawn(py.cmd, args, {
        cwd: dataDir,
        stdio: ['ignore', logFd, logFd],
        windowsHide: true,
        env: {
          ...process.env,
          HLB_NODE_BIN: process.execPath,
        },
      })
      fs.closeSync(logFd)

      child.on('exit', (code, signal) => {
        if (!disposed) {
          log('warn', `HumanLoop Bridge exited (code=${code}, signal=${signal}); see ${logPath}`)
        }
        child = null
      })

      log('info', `HumanLoop Bridge starting at http://${host}:${port} (UI & MCP /mcp; dataDir=${dataDir})`)
    } catch (err) {
      log('error', `failed to start HumanLoop Bridge: ${err?.message || err}`)
    }
  })()
}

export default { name, inject, apply }
