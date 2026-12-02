/**
 * Zero-dependency ESM Cordis plugin wrapper for DeepSeek Harness (dsh).
 * Automatically starts the local HumanLoop Bridge server alongside dsh and cleans up on dispose.
 */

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
          resolve({ ok: parsed?.ok === true, version: parsed?.version || null })
        } catch (_) {
          resolve({ ok: true, version: null })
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

function summarizeToolResult(result) {
  if (result == null) return null
  if (typeof result === 'string') return result.slice(0, 600)
  if (typeof result !== 'object') return String(result).slice(0, 600)
  let text = ''
  if (Array.isArray(result.content)) {
    text = result.content
      .slice(0, 6)
      .map((item) => (item && typeof item === 'object' ? String(item.text ?? '') : String(item ?? '')))
      .filter(Boolean)
      .join('\n')
      .slice(0, 600)
  } else if (typeof result.content === 'string') {
    text = result.content.slice(0, 600)
  }
  const errMsg =
    typeof result.error === 'string'
      ? result.error.slice(0, 300)
      : result.error && typeof result.error === 'object'
        ? String(result.error.message || '').slice(0, 300)
        : undefined
  return {
    isError: Boolean(result.isError),
    ...(errMsg ? { error: errMsg } : {}),
    ...(typeof result.exitCode === 'number' ? { exitCode: result.exitCode } : {}),
    ...(typeof result.exit_code === 'number' ? { exit_code: result.exit_code } : {}),
    content: text,
  }
}

export function apply(ctx, config = {}) {
  const host = String(config.host || process.env.HLB_HOST || '127.0.0.1')
  const port = Number(config.port || process.env.HLB_PORT || 8766)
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

  const nativeToolHook = config.nativeToolHook !== false
  const failClosed = Boolean(config.failClosed)

  if (nativeToolHook && ctx && typeof ctx.on === 'function') {
    ctx.on('tools/pre-execute', async (exec, next) => {
      if (!exec || !exec.agent || exec.parent !== undefined) {
        return next()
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
      if (pre === null && failClosed) {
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
      if (!exec || !exec.agent || exec.parent !== undefined) {
        return
      }
      const errCode = result?.error?.info?.code
      if (errCode === 'HUMANLOOP_BREAKPOINT' || errCode === 'HUMANLOOP_UNREACHABLE') {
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
          if (health.version && health.version !== PKG_VERSION) {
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
