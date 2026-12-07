import assert from 'node:assert/strict'
import { summarizeToolResult } from '../lib/index.js'

let checks = 0
const ok = value => { assert.ok(value); checks++ }
const passed = 'Ran 12 tests in 0.123s\n\nOK\n'
const cases = {
  normal: { exitCode: 0, content: [{ type: 'text', text: passed }] },
  snake: { exit_code: 0, output: passed },
  long: { exitCode: 0, content: 'test_example ... ok\n'.repeat(700) + passed },
  failed_middle: { exitCode: 0, content: 'x'.repeat(70000) + '\nERROR: hidden_failure\nTraceback (most recent call last):\nFAILED (errors=1)\n' + 'x'.repeat(70000) + '\n' + passed },
  truncated_ok: { exitCode: 0, content: 'x'.repeat(140000) + '\n' + passed },
  upstream_truncated: { exitCode: 0, content: passed, truncated: true },
  bool_exit: { exitCode: false, content: passed },
  failed_exit: { exitCode: 1, content: passed },
  failed_full: { exitCode: 0, content: 'ERROR: example\nFAILED (errors=1)\n' + passed },
  content7error: { exitCode: 0, content: [...Array.from({ length: 6 }, () => ({ text: 'test_ok ... ok' })), { text: 'Traceback (most recent call last):\nFAILED\n' + passed }] },
  errorflag: { exitCode: 0, content: passed, isError: true },
  ambiguous_code: { exitCode: 0, exit_code: true, content: passed },
}
const payloads = Object.fromEntries(Object.entries(cases).map(([name, value]) => [name, summarizeToolResult(value)]))
ok(payloads.normal.content === passed && payloads.normal.exitCode === 0)
ok(payloads.normal.truncated === false)
ok(payloads.snake.content === passed && payloads.snake.exit_code === 0)
ok(payloads.long.content === cases.long.content && !payloads.long.truncated)
ok(payloads.long.content.endsWith(passed) && payloads.long.content.length > 600)
ok(payloads.failed_middle.truncated && payloads.failed_middle.content.endsWith(passed))
ok(['FAILED', 'ERROR', 'Traceback'].every(x => payloads.failed_middle.failure_markers.includes(x)))
ok(payloads.failed_middle.content.includes('middle omitted'))
ok(Buffer.byteLength(payloads.failed_middle.content) <= 65536)
ok(payloads.truncated_ok.truncated && payloads.truncated_ok.content.endsWith(passed))
ok(payloads.upstream_truncated.truncated)
ok(payloads.bool_exit.exitCode === false)
ok(payloads.failed_full.failure_markers.includes('ERROR'))
ok(payloads.content7error.content.includes('Traceback') && payloads.content7error.failure_markers.includes('FAILED'))
ok(payloads.errorflag.isError)
ok(payloads.ambiguous_code.exit_code === true)
const unicode = summarizeToolResult({ content: '中😀'.repeat(18000) + '\n' + passed })
ok(unicode.truncated && !unicode.content.includes('\uFFFD'))
ok(Buffer.byteLength(unicode.content) <= 65536)
ok(summarizeToolResult('x'.repeat(80000)).truncated)
ok(summarizeToolResult({ error: 'x'.repeat(3000), content: passed }).truncated)
console.log(JSON.stringify(process.argv.includes('--payloads') ? payloads : { checks, real_model_calls: 0, real_tool_executions: 0 }))
