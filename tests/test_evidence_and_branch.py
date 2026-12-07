"""Tests for content-addressed blob deduplication, symlink safety, objective evidence, and cold-start branching."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from brancher import create_branch  # noqa: E402
from evidence import compute_evidence  # noqa: E402
from store import BridgeStore  # noqa: E402


class TestEvidenceAndBranch(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = BridgeStore(self.base / "runtime")
        self.ws = self.base / "repo"
        self.ws.mkdir()
        self.outside = self.base / "secret.txt"
        self.outside.write_text("TOP_SECRET\n", encoding="utf-8")

        (self.ws / "main.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.ws / "README.md").write_text("# Demo\n", encoding="utf-8")
        self.has_symlink = False
        try:
            os.symlink(self.outside, self.ws / "escape_link.txt")
            self.has_symlink = True
        except OSError:
            self.has_symlink = False

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_blob_dedup_symlink_safety_evidence_and_branch_restore(self) -> None:
        meta = self.store.create_session(workspace_dir=str(self.ws), title="demo", mode="off")
        sid = meta["session_id"]

        # C01 snapshot
        c1, _ = self.store.submit_checkpoint(
            title="基线 C01",
            problem="初始化项目",
            plan="修改 main.py 并运行测试",
            claimed_outcome="in_progress",
            workspace_dir=str(self.ws),
            session_id=sid,
            evidence_builder=compute_evidence,
        )
        m1 = self.store.get_snapshot_manifest(sid, "C01")
        assert m1 is not None
        self.assertIn("main.py", m1["files"])
        self.assertNotIn("escape_link.txt", m1["files"])
        if self.has_symlink:
            self.assertTrue(any(s["path"] == "escape_link.txt" and s["reason"] == "symlink" for s in m1["skipped"]))
        blobs_after_c1 = list((self.base / "runtime" / "blobs").rglob("*"))
        blob_files_c1 = [p for p in blobs_after_c1 if p.is_file()]
        self.assertEqual(len(blob_files_c1), 2)  # main.py + README.md

        # Mutate workspace: edit main.py, add helper.py, delete README.md
        (self.ws / "main.py").write_text("def add(a, b):\n    return a - b  # bug\n", encoding="utf-8")
        (self.ws / "helper.py").write_text("X = 1\n", encoding="utf-8")
        (self.ws / "README.md").unlink()

        # Simulate 3 consecutive errors + false milestone_passed claim
        self.store.handle_post_tool(session_id=sid, tool_name="Edit", tool_input={"file_path": "main.py"}, tool_response={"ok": True})
        for _ in range(3):
            self.store.handle_post_tool(
                session_id=sid,
                tool_name="bash",
                tool_input={"command": "pytest"},
                tool_response={"exit_code": 1, "stderr": "AssertionError: add(1,2) != 3"},
            )

        c2, _ = self.store.submit_checkpoint(
            title="错误修改 C02",
            problem="尝试修改 add",
            plan="完成交付",
            claimed_outcome="milestone_passed",
            workspace_dir=str(self.ws),
            session_id=sid,
            evidence_builder=compute_evidence,
        )
        ev2 = c2["objective_evidence"]
        ws_diff = ev2["workspace_diff"]
        self.assertEqual(ws_diff["basis"], "snapshot_diff")
        self.assertEqual(ws_diff["added"], ["helper.py"])
        self.assertEqual(ws_diff["modified"], ["main.py"])
        self.assertEqual(ws_diff["deleted"], ["README.md"])
        self.assertTrue(any("-    return a + b" in p["diff"] for p in ws_diff["patches"]))

        flags = {f["code"]: f for f in ev2["discrepancy_flags"]}
        self.assertIn("consecutive_failures", flags)
        self.assertIn("claim_contradicts_last_exec", flags)
        # Trace v0.3 schema alignment
        for fl in flags.values():
            self.assertEqual(fl["basis"], "static_rule")
            self.assertEqual(fl["validation_status"], "candidate")
            self.assertTrue(fl["source_event_ids"])

        # Structured claimed_outcome avoids false positive when text says "还没通过" with in_progress
        self.store.handle_post_tool(
            session_id=sid,
            tool_name="bash",
            tool_input={"command": "pytest"},
            tool_response={"exit_code": 1, "stderr": "still failing"},
        )
        c3, _ = self.store.submit_checkpoint(
            title="还没通过测试",
            problem="确认还没通过，排查中",
            plan="继续修",
            claimed_outcome="in_progress",
            workspace_dir=str(self.ws),
            session_id=sid,
            evidence_builder=compute_evidence,
        )
        c3_codes = {f["code"] for f in c3["objective_evidence"]["discrepancy_flags"]}
        self.assertNotIn("claim_contradicts_last_exec", c3_codes)

        # Unchanged files between C02 and C03 must NOT duplicate blobs
        blob_files_c3 = [p for p in (self.base / "runtime" / "blobs").rglob("*") if p.is_file()]
        self.assertEqual(len(blob_files_c3), 4)  # v1 main, README, v2 main, helper

        # Branch from historical C01 AFTER C02/C03 mutated workspace -> MUST match C01 exactly!
        br = create_branch(self.store, sid, "C01", guidance="从干净基线重新实现加法并加单测")
        br_ws = Path(br["workspace_dir"])
        self.assertEqual((br_ws / "main.py").read_text(encoding="utf-8"), "def add(a, b):\n    return a + b\n")
        self.assertTrue((br_ws / "README.md").is_file())
        self.assertFalse((br_ws / "helper.py").exists())
        self.assertFalse((br_ws / "escape_link.txt").exists())

        self.assertFalse((br_ws / 'HANDOFF_CONTINUATION.md').exists())
        handoff = Path(br['handoff_path']).read_text(encoding="utf-8")
        self.assertIn("从干净基线重新实现加法并加单测", handoff)
        self.assertIn("C01", handoff)

        lineage = self.store.family_lineage(br["session_id"])
        self.assertEqual(lineage["root_session_id"], sid)
        self.assertEqual(len(lineage["nodes"]), 2)


if __name__ == "__main__":
    unittest.main()
