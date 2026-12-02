"""Tests for multi-frame concatenated dsh session.jsonl.zstd streaming parser & incremental sync."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dsh_log_parser import (  # noqa: E402
    _decode_zstd_via_node,
    count_zstd_frames,
    discover_dsh_logs,
    expand_user_path,
    read_dsh_log_lines,
    sync_dsh_log,
)
from store import BridgeStore  # noqa: E402


def _compress_zstd_frame(records: list[dict]) -> bytes:
    raw = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
    zstd_bin = shutil.which("zstd")
    if zstd_bin:
        proc = subprocess.run([zstd_bin, "-c"], input=raw, capture_output=True, check=True)
        return proc.stdout
    node_bin = shutil.which("node")
    if node_bin:
        js = (
            "const fs = require('node:fs'); const zlib = require('node:zlib');"
            "const buf = fs.readFileSync(0);"
            "process.stdout.write(zlib.zstdCompressSync(buf));"
        )
        proc = subprocess.run([node_bin, "-e", js], input=raw, capture_output=True, check=True)
        return proc.stdout
    raise AssertionError("zstd binary or Node 22.15+ required for test")


class TestDshLogParser(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = BridgeStore(self.base / "runtime")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_multiframe_zstd_incremental_and_truncation_reset(self) -> None:
        log_path = self.base / "session.jsonl.zstd"
        frame1 = [
            {"seq": 1, "type": "turn/start", "data": {"turn": 1}},
            {"seq": 2, "type": "user/message", "data": {"content": "fix bug"}},
        ]
        frame2 = [
            {"seq": 3, "type": "tool/call", "data": {"name": "bash", "arguments": {"command": "pytest"}}},
            {"seq": 4, "type": "tool/result", "data": {"name": "bash", "exit_code": 1, "output": "FAILED"}},
        ]
        frame3 = [
            {"seq": 5, "type": "compaction/summary", "data": {"summary": "compacted early steps"}},
            {"seq": 6, "type": "hook/invoked", "data": {"hook": "PreToolUse"}},
            {"seq": 7, "type": "turn/end", "data": {"turn": 1, "reason": "completed"}},
        ]
        log_path.write_bytes(_compress_zstd_frame(frame1) + _compress_zstd_frame(frame2) + _compress_zstd_frame(frame3))

        self.assertEqual(count_zstd_frames(log_path), 3)
        lines = read_dsh_log_lines(log_path)
        self.assertEqual(len(lines), 7)

        meta = self.store.create_session(title="dsh-log-test")
        sid = meta["session_id"]

        # First sync imports all 7 events across all 3 zstd frames
        r1 = sync_dsh_log(self.store, sid, log_path)
        self.assertFalse(r1["unchanged"])
        self.assertFalse(r1["reset_detected"])
        self.assertEqual(r1["imported_count"], 7)
        self.assertEqual(r1["zstd_frames"], 3)

        # Second sync with unchanged (size, mtime_ns) short-circuits
        r2 = sync_dsh_log(self.store, sid, log_path)
        self.assertTrue(r2["unchanged"])
        self.assertEqual(r2["imported_count"], 0)

        # Append a 4th frame -> imports ONLY the 2 new lines
        frame4 = [
            {"seq": 8, "type": "turn/start", "data": {"turn": 2}},
            {"seq": 9, "type": "assistant/message", "data": {"content": "done"}},
        ]
        with log_path.open("ab") as fh:
            fh.write(_compress_zstd_frame(frame4))
        os.utime(log_path, None)

        r3 = sync_dsh_log(self.store, sid, log_path)
        self.assertFalse(r3["unchanged"])
        self.assertFalse(r3["reset_detected"])
        self.assertEqual(r3["imported_count"], 2)
        self.assertEqual(r3["total_lines"], 9)

        # Truncate / rebuild log file with fewer lines -> explicit reset detected
        rebuilt = [{"seq": 1, "type": "turn/start", "data": {"turn": 1}}]
        log_path.write_bytes(_compress_zstd_frame(rebuilt))
        r4 = sync_dsh_log(self.store, sid, log_path)
        self.assertTrue(r4["reset_detected"])
        self.assertEqual(r4["imported_count"], 1)

        events = self.store.read_events(sid)
        self.assertTrue(any(e["type"] == "dsh_log_reset" for e in events))
        dsh_types = [e["payload"]["dsh_type"] for e in events if e["type"] == "dsh_event"]
        self.assertIn("compaction/summary", dsh_types)
        self.assertIn("hook/invoked", dsh_types)

    def test_expand_user_path_and_discover_dsh_logs(self) -> None:
        fake_root = self.base / "dsh-home"
        s1 = fake_root / "sessions" / "sess-old" / "session.jsonl.zstd"
        s2 = fake_root / "sessions" / "sess-new" / "session.jsonl.zstd"
        ignored = fake_root / "node_modules" / "pkg" / "session.jsonl.zstd"
        for p in (s1, s2, ignored):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(_compress_zstd_frame([{"seq": 1, "type": "turn/start", "data": {"turn": 1}}]))
        os.utime(s1, (1900000000, 1900000000))
        os.utime(s2, (1900001000, 1900001000))

        # Windows-style %VAR% + surrounding quotes must resolve cleanly
        old_env = os.environ.get("HLB_TEST_ROOT")
        os.environ["HLB_TEST_ROOT"] = str(fake_root)
        try:
            expanded = expand_user_path('"%HLB_TEST_ROOT%/sessions/sess-new/session.jsonl.zstd"')
            self.assertEqual(expanded, s2.resolve())
        finally:
            if old_env is None:
                os.environ.pop("HLB_TEST_ROOT", None)
            else:
                os.environ["HLB_TEST_ROOT"] = old_env

        disc = discover_dsh_logs(limit=100, extra_roots=[fake_root])
        paths = [item["path"] for item in disc["logs"]]
        self.assertIn(str(s2.resolve()), paths)
        self.assertIn(str(s1.resolve()), paths)
        self.assertLess(paths.index(str(s2.resolve())), paths.index(str(s1.resolve())))
        self.assertNotIn(str(ignored.resolve()), paths)

    def test_node_builtin_zstd_multiframe_decoder(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not installed")
        log_path = self.base / "multi_node.jsonl.zstd"
        f1 = [{"seq": 1, "type": "turn/start"}, {"seq": 2, "type": "user/message"}]
        f2 = [{"seq": 3, "type": "tool/call"}]
        f3 = [{"seq": 4, "type": "tool/result"}, {"seq": 5, "type": "turn/end"}]
        log_path.write_bytes(_compress_zstd_frame(f1) + _compress_zstd_frame(f2) + _compress_zstd_frame(f3))

        lines = _decode_zstd_via_node(log_path)
        self.assertIsNotNone(lines)
        assert lines is not None
        self.assertEqual(len(lines), 5)
        self.assertEqual([json.loads(x)["seq"] for x in lines], [1, 2, 3, 4, 5])

    def test_dsh_v4_nested_schema_and_call_id_mapping(self) -> None:
        log_path = self.base / "session.v4.jsonl.zstd"
        records = [
            {"type": "step/start", "seq": 10, "time": 1796126425567, "data": {"turn": 1, "step": 1}},
            {
                "type": "assistant/message",
                "seq": 11,
                "time": 1796126428324,
                "data": {
                    "turn": 1,
                    "step": 1,
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "reasoning", "text": "check workspace"},
                            {"type": "tool-call", "id": "call_1", "name": "pwsh"},
                        ],
                    },
                },
            },
            {
                "type": "tool/call",
                "seq": 12,
                "time": 1796126428325,
                "data": {
                    "turn": 1,
                    "step": 1,
                    "callId": "call_1",
                    "name": "pwsh",
                    "arguments": "{\"command\":\"echo hi\"}",
                },
            },
            {
                "type": "tool/result",
                "seq": 13,
                "time": 1796126428926,
                "data": {
                    "turn": 1,
                    "step": 1,
                    "message": {
                        "role": "tool",
                        "toolCallId": "call_1",
                        "isError": True,
                        "content": [{"type": "text", "text": "boom error"}],
                    },
                },
            },
            {
                "type": "turn/end",
                "seq": 14,
                "time": 1796126585325,
                "data": {"turn": 1, "reason": {"kind": "error", "error": {"message": "bad json"}}},
            },
        ]
        log_path.write_bytes(_compress_zstd_frame(records))

        meta = self.store.create_session(title="dsh-v4-test")
        sid = meta["session_id"]
        res = sync_dsh_log(self.store, sid, log_path)
        self.assertEqual(res["imported_count"], 5)
        self.assertEqual(res["parse_errors"], 0)

        events = [e["payload"] for e in self.store.read_events(sid) if e["type"] == "dsh_event"]
        by_type = {e["dsh_type"]: e for e in events}
        self.assertIn("[reasoning] check workspace", by_type["assistant/message"]["summary"])
        self.assertIn("[tool-call:pwsh]", by_type["assistant/message"]["summary"])
        self.assertEqual(by_type["tool/call"]["tool_name"], "pwsh")
        self.assertIn('{"command": "echo hi"}', by_type["tool/call"]["summary"])
        self.assertEqual(by_type["tool/result"]["tool_name"], "pwsh")
        self.assertTrue(by_type["tool/result"]["failed"])
        self.assertIn("boom error", by_type["tool/result"]["summary"])
        self.assertTrue(by_type["turn/end"]["failed"])
        self.assertIn("bad json", by_type["turn/end"]["summary"])
        self.assertTrue(by_type["step/start"]["dsh_ts"].endswith("Z"))


if __name__ == "__main__":
    unittest.main()
