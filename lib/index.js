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
      res.resume()
      resolve(res.statusCode === 200)
    })
    req.on('error', () => resolve(false))
    req.on('timeout', () => {
      req.destroy()
      resolve(false)
    })
  })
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
      const alreadyUp = await checkHealth(host, port)
      if (alreadyUp || disposed) {
        if (alreadyUp) {
          log('info', `reusing running HumanLoop Bridge at http://${host}:${port}`)
        }
        return
      }

      const py = findPython(config.python)
      if (!py) {
        log('error', 'Python 3.10+ not found in PATH; install Python or set HLB_PYTHON to start HumanLoop Bridge.')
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
        cwd: PKG_ROOT,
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
