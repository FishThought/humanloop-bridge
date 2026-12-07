// Parse actual zstd frame boundaries; never find boundaries by searching magic bytes.
import fs from 'node:fs';
import zlib from 'node:zlib';
import { once } from 'node:events';

const [input, reportPath] = process.argv.slice(2);
if (!input || !reportPath) throw new Error('usage: node decode.mjs INPUT REPORT');
const bytes = fs.readFileSync(input);
const frames = [];
let p = 0, outputBytes = 0, failure = null;
function need(n) { if (p + n > bytes.length) throw new Error('incomplete_frame'); }
function advance(n) { need(n); p += n; }
async function emit(b) { if (!process.stdout.write(b)) await once(process.stdout, 'drain'); }
try {
  while (p < bytes.length) {
    const start = p;
    need(4);
    const magic = bytes.readUInt32LE(p); p += 4;
    if ((magic & 0xfffffff0) >>> 0 === 0x184d2a50) {
      need(4); const n = bytes.readUInt32LE(p); p += 4; advance(n);
      frames.push({start, end: p, kind: 'skippable', output_start: outputBytes, output_end: outputBytes});
      continue;
    }
    if (magic !== 0xfd2fb528) throw new Error('invalid_frame_magic');
    need(1); const descriptor = bytes[p++];
    if (descriptor & 0x18) throw new Error('reserved_frame_header_bits');
    const single = !!(descriptor & 0x20), flag = descriptor >>> 6;
    if (!single) advance(1);
    advance([0, 1, 2, 4][descriptor & 3]);
    advance(flag === 0 ? (single ? 1 : 0) : [0, 2, 4, 8][flag]);
    let last = false;
    while (!last) {
      need(3); const h = bytes.readUIntLE(p, 3); p += 3;
      last = !!(h & 1); const type = (h >>> 1) & 3, size = h >>> 3;
      if (type === 3 || size > 131072) throw new Error('invalid_block_header');
      advance(type === 1 ? 1 : size);
    }
    if (descriptor & 4) advance(4);
    // zstdDecompressSync on concatenated input stops after one frame in this Node build.
    // Exact boundaries also prevent its permissive truncated-buffer behavior masking tails.
    const decoded = zlib.zstdDecompressSync(bytes.subarray(start, p), {maxOutputLength: 64 * 1024 * 1024});
    await emit(decoded);
    frames.push({start, end: p, kind: 'zstd', output_start: outputBytes, output_end: outputBytes + decoded.length});
    outputBytes += decoded.length;
  }
} catch (error) {
  failure = {code: String(error.message), failed_offset: frames.length ? frames[frames.length - 1].end : 0};
}
fs.writeFileSync(reportPath, JSON.stringify({input_bytes: bytes.length, output_bytes: outputBytes, frames, failure}));
if (failure) process.exitCode = 2;
