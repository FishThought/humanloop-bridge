"""End-to-end tests for MCP Streamable HTTP + SSE keepalive, Hook CLI, auth, and anti-collision."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import BridgeServer  # noqa: E402


class TestMcpAndHooks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.data_dir = self.base / "runtime"
        self.workspace = self.base / "project"
        self.workspace.mkdir()
        (self.workspace / "app.py").write_text("print('v1')\n", encoding="utf-8")

        self.srv = BridgeServer(
            host="127.0.0.1",
            port=0,
            data_dir=self.data_dir,
            auth_enabled=True,
            keepalive_interval=0.15,
        )
        self.srv.start_background()
        self.token = self.srv.app.auth_token
        assert self.token is not None

    def tearDown(self) -> None:
        self.srv.close()
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body=None,
        *,
        headers=None,
        with_auth: bool = True,
    ):
        hdrs = dict(headers or {})
        if with_auth:
            hdrs.setdefault("X-HLB-Token", self.token)
        data = None
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.srv.base_url + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, dict(resp.headers.items()), raw
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            return exc.code, dict(exc.headers.items()), raw

    def _run_hook(self, phase: str, payload: dict, *, server_url: str | None = None, fail_closed: bool = False):
        cmd = [
            sys.executable,
            str(ROOT / "hook_client.py"),
            phase,
            "--server",
            server_url or self.srv.base_url,
            "--token-file",
            str(self.data_dir / "auth.token"),
        ]
        if fail_closed:
            cmd.append("--fail-closed")
        return subprocess.run(
            cmd,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=10,
        )

    def test_auth_and_mcp_streamable_http_protocol(self) -> None:
        # auth.token must be 0600 on POSIX
        if os.name != "nt":
            mode = stat.S_IMODE((self.data_dir / "auth.token").stat().st_mode)
            self.assertEqual(mode, 0o600)

        # Unauthenticated request rejected with 401
        status, _, _ = self._req("GET", "/api/sessions", with_auth=False)
        self.assertEqual(status, 401)

        # GET /mcp must return 405 with Allow: POST, DELETE
        status, hdrs, _ = self._req("GET", "/mcp")
        self.assertEqual(status, 405)
        self.assertIn("POST", hdrs.get("Allow", ""))

        # initialize -> returns Mcp-Session-Id
        status, hdrs, raw = self._req(
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "dsh"}}},
        )
        self.assertEqual(status, 200)
        mcp_sid = hdrs.get("Mcp-Session-Id")
        self.assertTrue(mcp_sid)
        init_res = json.loads(raw)["result"]
        self.assertEqual(init_res["protocolVersion"], "2025-03-26")

        # notifications/initialized -> MUST return 202 Accepted with empty body
        status, _, raw = self._req(
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={"Mcp-Session-Id": mcp_sid},
        )
        self.assertEqual(status, 202)
        self.assertEqual(raw, "")

        # tools/list -> contains structured hl_checkpoint schema
        status, _, raw = self._req(
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"Mcp-Session-Id": mcp_sid},
        )
        self.assertEqual(status, 200)
        tools = {t["name"]: t for t in json.loads(raw)["result"]["tools"]}
        self.assertIn("hl_checkpoint", tools)
        props = tools["hl_checkpoint"]["inputSchema"]["properties"]
        self.assertIn("claimed_outcome", props)
        self.assertIn("verified_facts", props)
        self.assertIn("open_questions", props)

        # DELETE /mcp -> 204 No Content
        status, _, raw = self._req("DELETE", "/mcp", headers={"Mcp-Session-Id": mcp_sid})
        self.assertEqual(status, 204)
        self.assertEqual(raw, "")

    def test_sse_keepalive_blocking_checkpoint_and_hook_lock(self) -> None:
        # 1. Initialize MCP & attach session
        _, hdrs, _ = self._req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        mcp_sid = hdrs["Mcp-Session-Id"]
        _, _, raw = self._req(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "hl_attach", "arguments": {"workspace_dir": str(self.workspace)}},
            },
            headers={"Mcp-Session-Id": mcp_sid},
        )
        sid = json.loads(raw)["result"]["structuredContent"]["session_id"]

        # 2. Record a PostToolUse via hook_client.py
        post_res = self._run_hook(
            "post",
            {
                "session_id": "dsh-sess-1",
                "cwd": str(self.workspace),
                "tool_name": "bash",
                "tool_input": {"command": "pytest -q"},
                "tool_response": {"exit_code": 0, "stdout": "3 passed"},
            },
        )
        self.assertEqual(post_res.returncode, 0)

        # 3. Call hl_checkpoint in background thread with Accept: text/event-stream + progressToken
        sse_result = {}

        def call_checkpoint_sse():
            req = urllib.request.Request(
                self.srv.base_url + "/mcp",
                data=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "hl_checkpoint",
                        "arguments": {
                            "title": "阶段一",
                            "problem": "验证 SSE 保活与硬锁",
                            "plan": "继续实现下一步",
                            "claimed_outcome": "milestone_passed",
                            "verified_facts": ["pytest 3 passed"],
                            "workspace_dir": str(self.workspace),
                            "wait_seconds": 10,
                        },
                        "_meta": {"progressToken": "tok-42"},
                    },
                }).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "X-HLB-Token": self.token,
                    "Mcp-Session-Id": mcp_sid,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sse_result["ctype"] = resp.headers.get("Content-Type", "")
                sse_result["body"] = resp.read().decode("utf-8")

        t = threading.Thread(target=call_checkpoint_sse, daemon=True)
        t.start()

        # Wait until session enters paused state and at least 1 keepalive tick occurs
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            _, _, sraw = self._req("GET", f"/api/sessions/{sid}")
            if json.loads(sraw)["session"]["breakpoint"]["status"] == "paused":
                break
            time.sleep(0.05)
        time.sleep(0.35)  # allow >=2 keepalive ticks (keepalive_interval=0.15s)

        # 4. While paused, PreToolUse must BLOCK bash (exit 2) and ALLOW hl_wait_decision under any custom prefix
        blocked = self._run_hook(
            "pre",
            {"session_id": "dsh-sess-1", "cwd": str(self.workspace), "tool_name": "bash", "tool_input": {"command": "rm -rf /tmp/x"}},
        )
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("hl_wait_decision", blocked.stderr)

        allowed = self._run_hook(
            "pre",
            {"session_id": "dsh-sess-1", "cwd": str(self.workspace), "tool_name": "mcp__custom_srv__hl_wait_decision", "tool_input": {}},
        )
        self.assertEqual(allowed.returncode, 0)

        # 5. Operator decides -> unblocks SSE immediately
        st, _, _ = self._req(
            "POST",
            f"/api/sessions/{sid}/checkpoints/C01/decide",
            {"action": "guide", "guidance": "改用方案 B 并补边界测试"},
        )
        self.assertEqual(st, 200)
        t.join(timeout=5)
        self.assertFalse(t.is_alive())

        self.assertIn("text/event-stream", sse_result["ctype"])
        self.assertIn(": keepalive", sse_result["body"])
        self.assertIn("notifications/progress", sse_result["body"])
        self.assertIn("改用方案 B 并补边界测试", sse_result["body"])

    def test_timeout_fallback_and_wait_limit(self) -> None:
        _, _, raw = self._req(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "hl_checkpoint",
                    "arguments": {
                        "title": "短超时测试",
                        "external_session_id": "timeout-owner",
                        "problem": "p",
                        "plan": "q",
                        "workspace_dir": str(self.workspace),
                        "wait_seconds": 0.1,
                    },
                },
            },
        )
        out = json.loads(raw)["result"]["structuredContent"]
        self.assertEqual(out["status"], "waiting_human")
        sid = out["session_id"]
        cid = out["checkpoint_id"]

        # Configure max_empty_waits=2 and call hl_wait_decision twice without operator decision
        self._req("POST", f"/api/sessions/{sid}/mode", {"max_empty_waits": 2})
        _, _, r1 = self._req(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "hl_wait_decision", "arguments": {"session_id": sid, "checkpoint_id": cid, "wait_seconds": 0.08}},
            },
        )
        self.assertEqual(json.loads(r1)["result"]["structuredContent"]["status"], "waiting_human")

        _, _, r2 = self._req(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "hl_wait_decision", "arguments": {"session_id": sid, "checkpoint_id": cid, "wait_seconds": 0.08}},
            },
        )
        self.assertEqual(json.loads(r2)["result"]["structuredContent"]["status"], "wait_limit_reached")

        # Only the recorded owner is paused; unrelated free chat must not adopt it.
        free = self._run_hook("pre", {"cwd": str(self.workspace), "tool_name": "Edit"})
        self.assertEqual(free.returncode, 0)
        blocked = self._run_hook("pre", {"session_id": "timeout-owner", "cwd": str(self.workspace), "tool_name": "Edit"})
        self.assertEqual(blocked.returncode, 2)

    def test_auto_step_ignores_readonly_and_counts_actions(self) -> None:
        _, _, raw = self._req(
            "POST",
            "/api/sessions",
            {"workspace_dir": str(self.workspace), "mode": "auto_step"},
        )
        sid = json.loads(raw)["session"]["session_id"]
        self._req("POST", f"/api/sessions/{sid}/mode", {"max_ops_without_card": 3})

        # 15 read-only calls MUST NOT trigger must_checkpoint
        for i in range(15):
            r = self._run_hook(
                "post",
                {"session_id": "dsh-auto", "cwd": str(self.workspace), "tool_name": "Read", "tool_input": {"path": f"f{i}.py"}, "tool_response": {"ok": True}},
            )
            self.assertEqual(r.returncode, 0)
        pre_ok = self._run_hook("pre", {"session_id": "dsh-auto", "cwd": str(self.workspace), "tool_name": "Edit"})
        self.assertEqual(pre_ok.returncode, 0)

        # 3 mutating/exec calls MUST trigger must_checkpoint -> PreToolUse exit 2
        for i in range(3):
            self._run_hook(
                "post",
                {"session_id": "dsh-auto", "cwd": str(self.workspace), "tool_name": "Edit", "tool_input": {"path": "app.py"}, "tool_response": {"ok": True}},
            )
        pre_blk = self._run_hook("pre", {"session_id": "dsh-auto", "cwd": str(self.workspace), "tool_name": "bash"})
        self.assertEqual(pre_blk.returncode, 2)
        self.assertIn("hl_checkpoint", pre_blk.stderr)

    def test_dual_dsh_same_cwd_no_collision(self) -> None:
        # Two concurrent dsh processes in the exact same cwd with different external_session_id
        self._run_hook("post", {"session_id": "dsh-proc-A", "cwd": str(self.workspace), "tool_name": "bash", "tool_response": {"exit_code": 0}})
        self._run_hook("post", {"session_id": "dsh-proc-B", "cwd": str(self.workspace), "tool_name": "bash", "tool_response": {"exit_code": 0}})

        _, _, raw = self._req("GET", "/api/sessions")
        sessions = json.loads(raw)["sessions"]
        ext_ids = {s["external_session_id"] for s in sessions}
        self.assertEqual(ext_ids, {"dsh-proc-A", "dsh-proc-B"})
        self.assertEqual(len(sessions), 2)

    def test_offline_hook_fail_open_and_fail_closed(self) -> None:
        dead_url = "http://127.0.0.1:1"
        r_open = self._run_hook(
            "pre",
            {"session_id": "dsh-off", "cwd": str(self.workspace), "tool_name": "bash"},
            server_url=dead_url,
            fail_closed=False,
        )
        self.assertEqual(r_open.returncode, 0)
        gap_file = self.workspace / ".humanloop" / "capture_gaps.jsonl"
        self.assertTrue(gap_file.is_file())
        self.assertIn("capture_gap", gap_file.read_text(encoding="utf-8"))

        r_closed = self._run_hook(
            "pre",
            {"session_id": "dsh-off", "cwd": str(self.workspace), "tool_name": "bash"},
            server_url=dead_url,
            fail_closed=True,
        )
        self.assertEqual(r_closed.returncode, 2)


if __name__ == "__main__":
    unittest.main()
