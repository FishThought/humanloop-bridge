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

from dsh_log_parser import count_zstd_frames, read_dsh_log_lines, sync_dsh_log  # noqa: E402
from store import BridgeStore  # noqa: E402


def _compress_zstd_frame(records: list[dict]) -> bytes:
    zstd_bin = shutil.which("zstd")
    assert zstd_bin, "zstd binary required for test"
    raw = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
    proc = subprocess.run([zstd_bin, "-c"], input=raw, capture_output=True, check=True)
    return proc.stdout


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


if __name__ == "__main__":
    unittest.main()
