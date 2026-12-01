#!/usr/bin/env node
/**
 * Pure Node.js stdio -> Streamable HTTP MCP bridge for HumanLoop Bridge.
 * Auto-reads ~/.humanloop-bridge/runtime/auth.token (or HLB_TOKEN) when auth is enabled.
 */

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import readline from 'node:readline'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const serverUrl = (process.env.HLB_SERVER_URL || 'http://127.0.0.1:8766').replace(/\/+$/, '')
const sessionId = process.env.HLB_SESSION_ID || ''

function loadToken() {
  if (process.env.HLB_TOKEN) return process.env.HLB_TOKEN.trim()
  const candidates = [
    process.env.HLB_TOKEN_FILE,
    path.join(os.homedir(), '.humanloop-bridge', 'runtime', 'auth.token'),
    path.resolve(__dirname, '..', '.runtime', 'auth.token'),
  ].filter(Boolean)
  for (const p of candidates) {
    try {
      if (fs.existsSync(p)) {
        const tok = fs.readFileSync(p, 'utf8').trim()
        if (tok) return tok
      }
    } catch (_) {}
  }
  return ''
}

let mcpSessionId = ''
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })

for await (const rawLine of rl) {
  const line = rawLine.trim()
  if (!line) continue
  const headers = {
    'Content-Type': 'application/json',
    Accept: 'application/json, text/event-stream',
  }
  const token = loadToken()
  if (token) headers['X-HLB-Token'] = token
  if (sessionId) headers['X-HLB-Session'] = sessionId
  if (mcpSessionId) headers['Mcp-Session-Id'] = mcpSessionId

  try {
    const resp = await fetch(`${serverUrl}/mcp`, {
      method: 'POST',
      headers,
      body: line,
    })
    const sidHdr = resp.headers.get('mcp-session-id')
    if (sidHdr) mcpSessionId = sidHdr
    if (resp.status === 202) continue
    const ctype = (resp.headers.get('content-type') || '').toLowerCase()
    if (ctype.includes('text/event-stream') && resp.body) {
      const decoder = new TextDecoder()
      let buf = ''
      for await (const chunk of resp.body) {
        buf += decoder.decode(chunk, { stream: true })
        let idx
        while ((idx = buf.indexOf('\n')) >= 0) {
          const sline = buf.slice(0, idx).trim()
          buf = buf.slice(idx + 1)
          if (sline.startsWith('data:')) {
            const data = sline.slice(5).trim()
            if (data) process.stdout.write(data + '\n')
          }
        }
      }
    } else {
      const text = (await resp.text()).trim()
      if (text) process.stdout.write(text + '\n')
    }
  } catch (err) {
    try {
      const parsed = JSON.parse(line)
      if (parsed && parsed.id !== undefined && parsed.id !== null) {
        process.stdout.write(
          JSON.stringify({
            jsonrpc: '2.0',
            id: parsed.id,
            error: { code: -32000, message: `HumanLoop Bridge unreachable: ${err?.message || err}` },
          }) + '\n',
        )
      }
    } catch (_) {}
  }
}
