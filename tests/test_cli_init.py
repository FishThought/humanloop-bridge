"""Tests for cli.py init-dsh config generation (streamable-http and stdio modes)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class TestCliInit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.project = self.base / "my-task"
        self.project.mkdir()
        self.data_dir = self.base / "runtime"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_dsh_streamable_http_and_stdio(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "cli.py"),
                "--server",
                "http://127.0.0.1:8766",
                "--data-dir",
                str(self.data_dir),
                "init-dsh",
                "--project",
                str(self.project),
                "--transport",
                "streamable-http",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(proc.stdout)
        hooks_path = Path(out["hooks_json"])
        cordis_path = Path(out["cordis_patch_yml"])
        prompt_path = Path(out["agent_prompt_md"])

        self.assertTrue(hooks_path.is_file())
        self.assertTrue(cordis_path.is_file())
        self.assertTrue(prompt_path.is_file())

        hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertEqual(set(hooks["hooks"].keys()), {"PreToolUse", "PostToolUse", "Stop"})
        self.assertIn("hook_client.py", hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"])

        cordis = cordis_path.read_text(encoding="utf-8")
        self.assertIn("@deepseek-ai/dsh-mcp-client", cordis)
        self.assertIn("@deepseek-ai/dsh-hooks-claude-code", cordis)
        self.assertIn("transport: streamable-http", cordis)
        self.assertIn("X-HLB-Token:", cordis)

        # Also test stdio mode
        proc2 = subprocess.run(
            [
                sys.executable,
                str(ROOT / "cli.py"),
                "--server",
                "http://127.0.0.1:8766",
                "--data-dir",
                str(self.data_dir),
                "init-dsh",
                "--project",
                str(self.project),
                "--transport",
                "stdio",
                "--fail-closed",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc2.returncode, 0)
        cordis2 = cordis_path.read_text(encoding="utf-8")
        self.assertIn("transport: stdio", cordis2)
        self.assertIn("--stdio", cordis2)
        hooks2 = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("--fail-closed", hooks2["hooks"]["PreToolUse"][0]["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
