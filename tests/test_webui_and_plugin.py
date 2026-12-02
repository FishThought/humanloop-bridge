"""Tests for standalone Web UI static serving and Node.js Cordis plugin wrapper."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import BridgeServer  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestWebUIAndPlugin(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.srv = BridgeServer(host="127.0.0.1", port=0, data_dir=self.base / "rt", auth_enabled=True)
        self.srv.start_background()

    def tearDown(self) -> None:
        self.srv.close()
        self.tmp.cleanup()

    def test_static_webui_served_and_traversal_blocked(self) -> None:
        # Root & static assets load without auth token so browser can display login modal
        for path, needle in (
            ("/", "HumanLoop Bridge"),
            ("/static/app.js", "hlb_token"),
            ("/static/style.css", "--primary"),
        ):
            with urllib.request.urlopen(self.srv.base_url + path, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn(needle, body)

        # Path traversal must be rejected
        try:
            urllib.request.urlopen(self.srv.base_url + "/static/../server.py", timeout=5)
            self.fail("expected HTTPError for traversal path")
        except urllib.error.HTTPError as exc:
            self.assertIn(exc.code, (400, 404))

    def test_node_cordis_plugin_starts_and_disposes_server(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        # Validate JS syntax across plugin and frontend
        for js_file in (
            ROOT / "lib" / "index.js",
            ROOT / "lib" / "mcp-stdio.mjs",
            ROOT / "lib" / "zstd-cat.mjs",
            ROOT / "static" / "app.js",
        ):
            chk = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=chk.stderr)

        # Dynamically invoke apply(ctx, config) on a free ephemeral port and verify health + clean dispose
        port = _free_port()
        data_dir = self.base / "plugin-rt"
        script = f"""
import {{ apply }} from {json.dumps((ROOT / "lib" / "index.js").as_uri())};
const cleanups = [];
const ctx = {{ effect(fn) {{ cleanups.push(fn()); }} }};
apply(ctx, {{ host: '127.0.0.1', port: {port}, dataDir: {json.dumps(str(data_dir))}, localLoopbackNoAuth: true }});

let healthy = false;
for (let i = 0; i < 40; i++) {{
  try {{
    const r = await fetch('http://127.0.0.1:{port}/api/health');
    if (r.ok) {{
      const j = await r.json();
      if (j.ok === true && j.auth_required === false) {{
        healthy = true;
        break;
      }}
    }}
  }} catch (_) {{}}
  await new Promise(r => setTimeout(r, 100));
}}
for (const c of cleanups) c();
if (!healthy) {{
  console.error('plugin failed to start server');
  process.exit(1);
}}
console.log('PLUGIN_SMOKE_OK');
"""
        proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("PLUGIN_SMOKE_OK", proc.stdout)

    def test_node_cordis_native_tools_execute_hook_and_hard_lock(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        # Start a local loopback no-auth server and test lib/index.js ctx.on('tools/execute')
        srv_no_auth = BridgeServer(host="127.0.0.1", port=0, data_dir=self.base / "rt-native", auth_enabled=False)
        srv_no_auth.start_background()
        try:
            port = srv_no_auth.port
            ws = self.base / "native-ws"
            ws.mkdir()
            script = f"""
import {{ apply }} from {json.dumps((ROOT / "lib" / "index.js").as_uri())};
const handlers = {{}};
const ctx = {{
  on(event, fn) {{ handlers[event] = fn; }},
  effect() {{}},
}};
apply(ctx, {{
  host: '127.0.0.1',
  port: {port},
  autoStart: false,
  localLoopbackNoAuth: true,
}});
const hook = handlers['tools/execute'];
if (typeof hook !== 'function') {{
  console.error('missing tools/execute listener');
  process.exit(1);
}}
const fakeAgent = {{ session: {{ id: 'dsh-native-sess-1', header: {{ id: 'dsh-native-sess-1', cwd: {json.dumps(str(ws))} }} }} }};

// 1. Read-only tool -> allowed & counted as readonly
let nextCalls = 0;
const r1 = await hook({{ name: 'read', arguments: {{ path: 'a.py' }}, agent: fakeAgent }}, async () => {{
  nextCalls += 1;
  return {{ content: [{{ type: 'text', text: 'ok' }}], isError: false }};
}});
if (r1.isError || nextCalls !== 1) process.exit(2);

// 2. Exec tool -> allowed & counted as action op
const r2 = await hook({{ name: 'pwsh', arguments: {{ command: 'echo 1' }}, agent: fakeAgent }}, async () => {{
  nextCalls += 1;
  return {{ content: [{{ type: 'text', text: '1' }}], isError: false }};
}});
if (r2.isError || nextCalls !== 2) process.exit(3);

// Check counters via API
const listRes = await (await fetch('http://127.0.0.1:{port}/api/sessions')).json();
const sess = listRes.sessions.find((s) => s.external_session_id === 'dsh-native-sess-1');
if (!sess || sess.breakpoint.readonly_ops_since_card !== 1 || sess.breakpoint.ops_since_card !== 1) {{
  console.error('unexpected counters', sess);
  process.exit(4);
}}

// 3. Request manual pause -> pwsh must be blocked without invoking next()
await fetch(`http://127.0.0.1:{port}/api/sessions/${{sess.session_id}}/pause`, {{
  method: 'POST',
  headers: {{ 'Content-Type': 'application/json' }},
  body: JSON.stringify({{ reason: 'native-lock-test' }}),
}});
const blocked = await hook({{ name: 'pwsh', arguments: {{ command: 'echo blocked' }}, agent: fakeAgent }}, async () => {{
  nextCalls += 1;
  return {{ content: [{{ type: 'text', text: 'SHOULD_NOT_RUN' }}], isError: false }};
}});
if (!blocked.isError || nextCalls !== 2 || !blocked.content[0].text.includes('native-lock-test')) {{
  console.error('hard lock failed', blocked, nextCalls);
  process.exit(5);
}}

// 4. HumanLoop MCP tool must still pass through while paused
const allowedHl = await hook({{ name: 'mcp__humanloop__hl_checkpoint', arguments: {{}}, agent: fakeAgent }}, async () => {{
  nextCalls += 1;
  return {{ content: [{{ type: 'text', text: 'checkpoint-ok' }}], isError: false }};
}});
if (allowedHl.isError || nextCalls !== 3) {{
  console.error('hl_checkpoint should pass', allowedHl, nextCalls);
  process.exit(6);
}}
console.log('NATIVE_CORDIS_HOOK_OK');
"""
            proc = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("NATIVE_CORDIS_HOOK_OK", proc.stdout)
        finally:
            srv_no_auth.close()

    def test_api_discover_logs_and_init_dsh_hooks(self) -> None:
        token = self.srv.app.auth_token
        assert token is not None
        headers = {"X-HLB-Token": token, "Content-Type": "application/json"}

        proj = self.base / "demo-proj"
        proj.mkdir()

        def req(method: str, path: str, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            r = urllib.request.Request(self.srv.base_url + path, data=data, headers=headers, method=method)
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        # Runtime info
        st, rt = req("GET", "/api/runtime-info")
        self.assertEqual(st, 200)
        self.assertEqual(rt["server_url"], self.srv.base_url)
        self.assertTrue(Path(rt["plugin_dir"]).is_dir())

        # Create session bound to demo-proj and invoke one-click init-dsh-hooks
        st, created = req("POST", "/api/sessions", {"workspace_dir": str(proj), "title": "ui-init-test"})
        self.assertEqual(st, 201)
        sid = created["session"]["session_id"]

        st, init_res = req("POST", f"/api/sessions/{sid}/init-dsh-hooks", {})
        self.assertEqual(st, 200)
        self.assertTrue(Path(init_res["hooks_json"]).is_file())
        self.assertTrue(Path(init_res["cordis_hooks_only_yml"]).is_file())
        self.assertIn("hooks-humanloop", init_res["hooks_only_yaml"])
        self.assertNotIn("mcp-humanloop", init_res["hooks_only_yaml"])
        self.assertIn("cordis-hooks-only.patch.yml", init_res["dsh_merge_prompt"])

        # Discover & auto-latest import using HLB_DSH_LOG_ROOTS
        dsh_root = self.base / "fake-dsh"
        log_file = dsh_root / "sessions" / "s1" / "session.jsonl"
        log_file.parent.mkdir(parents=True)
        log_file.write_text(
            json.dumps({"seq": 1, "type": "turn/start", "data": {"turn": 1}}) + "\n"
            + json.dumps({"seq": 2, "type": "assistant/message", "data": {"content": "hello"}}) + "\n",
            encoding="utf-8",
        )
        old_roots = os.environ.get("HLB_DSH_LOG_ROOTS")
        os.environ["HLB_DSH_LOG_ROOTS"] = str(dsh_root)
        try:
            st, disc = req("GET", "/api/dsh/logs?limit=5")
            self.assertEqual(st, 200)
            self.assertTrue(any(item["path"] == str(log_file.resolve()) for item in disc["logs"]))

            st, imp = req("POST", f"/api/sessions/{sid}/import-dsh-log", {"auto_latest": True})
            self.assertEqual(st, 200)
            self.assertEqual(imp["imported_count"], 2)

            # Corrupt zstd file must return clean HTTP 500 JSON (never drop connection / Failed to fetch)
            bad = dsh_root / "bad.jsonl.zstd"
            bad.write_bytes(b"not-a-valid-zstd-stream")
            try:
                req("POST", f"/api/sessions/{sid}/import-dsh-log", {"path": str(bad)})
                self.fail("expected HTTPError 500 on corrupt zstd")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 500)
                err_payload = json.loads(exc.read().decode("utf-8"))
                self.assertIn("error", err_payload)
        finally:
            if old_roots is None:
                os.environ.pop("HLB_DSH_LOG_ROOTS", None)
            else:
                os.environ["HLB_DSH_LOG_ROOTS"] = old_roots


if __name__ == "__main__":
    unittest.main()
