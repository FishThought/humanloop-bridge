import fs from 'node:fs'
import path from 'node:path'
import { createHash, randomUUID } from 'node:crypto'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
function fingerprint(names) {
  const hash = createHash('sha256')
  try {
    for (const name of [...new Set(names)].sort()) {
      hash.update(name); hash.update('\0'); hash.update(createHash('sha256').update(fs.readFileSync(path.join(root, name))).digest())
    }
    return hash.digest('hex')
  } catch { return null }
}
const loaded = Object.freeze({ schema: 'humanloop.plugin-build/v1', runtime_protocol: 1,
  instance_id: randomUUID(), pid: process.pid, started_at_unix: Date.now() / 1000,
  plugin_sha256: fingerprint(fs.readdirSync(path.join(root, 'lib')).filter(x => x.endsWith('.js')).map(x => 'lib/' + x)),
  expected_backend_sha256: fingerprint(fs.readdirSync(root).filter(x => x.endsWith('.py'))) })
export function loadedPluginIdentity() { return { ...loaded } }
export function checkRuntimeHandshake(health) {
  const build = health?.build
  const missing = ['task_runtime', 'host_events', 'free_chat_isolation'].filter(k => health?.capabilities?.[k] !== true)
  if (!health?.ok || build?.schema !== 'humanloop.build-handshake/v1' || build.runtime_protocol !== 1 || missing.length) {
    return { compatible: false, code: 'RUNTIME_CAPABILITY_MISMATCH', missing }
  }
  return { compatible: true, code: 'compatible',
    same_backend: !!loaded.expected_backend_sha256 && build.fingerprints?.backend === loaded.expected_backend_sha256,
    same_plugin: !!loaded.plugin_sha256 && build.fingerprints?.plugin === loaded.plugin_sha256 }
}
