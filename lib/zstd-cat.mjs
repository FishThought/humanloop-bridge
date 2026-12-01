#!/usr/bin/env node
/**
 * Zero-dependency multi-frame zstd decoder using Node.js built-in node:zlib (Node 22.15+).
 * Decodes concatenated zstd frames (such as dsh session.jsonl.zstd) to stdout.
 */

import fs from 'node:fs'
import zlib from 'node:zlib'

const filePath = process.argv[2]
if (!filePath) {
  process.stderr.write('usage: zstd-cat.mjs <path>\n')
  process.exit(1)
}

if (typeof zlib.zstdDecompressSync !== 'function') {
  process.stderr.write(`node ${process.version} does not expose zlib.zstdDecompressSync (requires Node 22.15+)\n`)
  process.exit(2)
}

const data = fs.readFileSync(filePath)
if (data.length === 0) {
  process.exit(0)
}

const MAGIC = Buffer.from([0x28, 0xb5, 0x2f, 0xfd])
const offsets = []
let pos = 0
while (pos < data.length) {
  const idx = data.indexOf(MAGIC, pos)
  if (idx < 0) break
  offsets.push(idx)
  pos = idx + 1
}

if (offsets.length === 0) {
  process.stderr.write('not a valid zstd stream (missing magic 28 B5 2F FD)\n')
  process.exit(1)
}
offsets.push(data.length)

let startIdx = 0
let endIdx = 1
while (startIdx < offsets.length - 1 && endIdx < offsets.length) {
  const slice = data.subarray(offsets[startIdx], offsets[endIdx])
  try {
    const out = zlib.zstdDecompressSync(slice)
    process.stdout.write(out)
    startIdx = endIdx
    endIdx = startIdx + 1
  } catch (err) {
    endIdx += 1
    if (endIdx >= offsets.length) {
      process.stderr.write(`zstd frame decode failed at offset ${offsets[startIdx]}: ${err?.message || err}\n`)
      process.exit(1)
    }
  }
}
