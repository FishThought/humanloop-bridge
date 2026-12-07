import assert from 'node:assert/strict'
import { loadedPluginIdentity, checkRuntimeHandshake } from '../lib/build-identity.js'
const build = loadedPluginIdentity()
const health = { ok: true, build: { schema: 'humanloop.build-handshake/v1', runtime_protocol: 1,
  fingerprints: { backend: build.expected_backend_sha256, plugin: build.plugin_sha256 } },
  capabilities: { task_runtime: true, host_events: true, free_chat_isolation: true } }
assert.deepEqual(checkRuntimeHandshake(health), { compatible: true, code: 'compatible', same_backend: true, same_plugin: true })
assert.equal(checkRuntimeHandshake({ ok: true, version: '0.1.5' }).compatible, false)
assert.equal(checkRuntimeHandshake({ ...health, capabilities: {} }).compatible, false)
assert.equal(checkRuntimeHandshake({ ...health, build: { ...health.build, runtime_protocol: 2 } }).compatible, false)
const old = { ...health, build: { ...health.build, fingerprints: { backend: 'stale', plugin: 'stale' } } }
assert.equal(checkRuntimeHandshake(old).same_backend, false)
assert.equal(checkRuntimeHandshake(old).same_plugin, false)
build.instance_id = 'mutated'
assert.notEqual(loadedPluginIdentity().instance_id, 'mutated')
console.log(JSON.stringify({ checks: 7, ok: true, real_native_calls: 0 }))
